"""Deterministic offline PaperBroker for KRX stocks and simulation."""

from __future__ import annotations

import asyncio
import math
import random
import time
from collections import deque
from datetime import date, datetime, timedelta
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx

from app.broker.base import (
    BrokerClient,
    InsufficientFundsError,
    InsufficientSharesError,
    OrderNotFoundError,
)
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
    utc_now_iso,
)

SEEDED_STOCKS: tuple[tuple[str, str, str, float, float], ...] = (
    ("005930", "삼성전자", "KOSPI", 72_500.0, 0.018),
    ("000660", "SK하이닉스", "KOSPI", 192_000.0, 0.025),
    ("035420", "NAVER", "KOSPI", 204_500.0, 0.020),
    ("035720", "카카오", "KOSPI", 44_200.0, 0.023),
    ("005380", "현대차", "KOSPI", 242_000.0, 0.021),
    ("000270", "기아", "KOSPI", 104_500.0, 0.020),
    ("105560", "KB금융", "KOSPI", 92_400.0, 0.019),
    ("068270", "셀트리온", "KOSPI", 188_000.0, 0.024),
)

SEED_TRADING_DAYS = 560
KST = ZoneInfo("Asia/Seoul")


def _parse_yahoo_candles(payload: dict[str, Any]) -> tuple[list[Candle], float | None]:
    """Parse Yahoo Finance chart JSON into deduplicated ascending KST daily candles."""
    results = (payload.get("chart") or {}).get("result") or []
    if not results:
        return [], None
    result = results[0]
    meta = result.get("meta") or {}
    timestamps = result.get("timestamp") or []
    quote = ((result.get("indicators") or {}).get("quote") or [{}])[0]
    opens = quote.get("open") or []
    highs = quote.get("high") or []
    lows = quote.get("low") or []
    closes = quote.get("close") or []
    volumes = quote.get("volume") or []

    by_date: dict[str, Candle] = {}
    for idx, ts in enumerate(timestamps):
        raw_close = closes[idx] if idx < len(closes) else None
        if raw_close is None:
            continue
        close_f = float(raw_close)
        if not math.isfinite(close_f) or close_f <= 0:
            continue

        raw_open = opens[idx] if idx < len(opens) else None
        open_f = (
            float(raw_open)
            if raw_open is not None and math.isfinite(float(raw_open)) and float(raw_open) > 0
            else close_f
        )
        raw_high = highs[idx] if idx < len(highs) else None
        high_candidates = [open_f, close_f]
        if raw_high is not None and math.isfinite(float(raw_high)) and float(raw_high) > 0:
            high_candidates.append(float(raw_high))
        high_f = max(high_candidates)

        raw_low = lows[idx] if idx < len(lows) else None
        low_candidates = [open_f, close_f]
        if raw_low is not None and math.isfinite(float(raw_low)) and float(raw_low) > 0:
            low_candidates.append(float(raw_low))
        low_f = min(low_candidates)

        raw_vol = volumes[idx] if idx < len(volumes) else 0
        vol_i = max(0, int(raw_vol)) if raw_vol is not None else 0

        dt_str = datetime.fromtimestamp(float(ts), tz=KST).date().isoformat()
        by_date[dt_str] = Candle(
            date=dt_str,
            open=round(open_f, 2),
            high=round(high_f, 2),
            low=round(low_f, 2),
            close=round(close_f, 2),
            volume=vol_i,
        )

    sorted_candles = [by_date[k] for k in sorted(by_date)]
    raw_mkt = meta.get("regularMarketPrice")
    mkt_price: float | None = None
    if raw_mkt is not None:
        mkt_f = float(raw_mkt)
        if math.isfinite(mkt_f) and mkt_f > 0:
            mkt_price = round(mkt_f, 2)
    return sorted_candles, mkt_price


def _round_krx_tick(price: float) -> float:
    """Round price to valid KRX tick size increment."""
    p = max(100.0, price)
    if p < 2_000:
        step = 1
    elif p < 5_000:
        step = 5
    elif p < 20_000:
        step = 10
    elif p < 50_000:
        step = 50
    elif p < 200_000:
        step = 100
    elif p < 500_000:
        step = 500
    else:
        step = 1_000
    return float(round(p / step) * step)


def _generate_trading_dates(count: int, end_date: date | None = None) -> list[str]:
    cursor = end_date or date(2026, 12, 9)
    dates: list[str] = []
    while len(dates) < count:
        if cursor.weekday() < 5:
            dates.append(cursor.isoformat())
        cursor -= timedelta(days=1)
    dates.reverse()
    return dates


class PaperBroker(BrokerClient):
    """Offline KRX paper broker with seeded candles, order book, and tick simulation."""

    def __init__(
        self,
        initial_cash: float = 50_000_000.0,
        account_no: str = "PAPER-KRX-01",
        seed: int = 42,
        *,
        enable_live_quotes: bool = False,
        http_client: httpx.AsyncClient | None = None,
        quote_ttl_seconds: float = 60.0,
        candle_ttl_seconds: float = 300.0,
    ) -> None:
        self._account_no = account_no
        self._initial_cash = float(initial_cash)
        self._cash = float(initial_cash)
        self._daily_start_equity = float(initial_cash)
        self._rng = random.Random(seed)
        self._positions: dict[str, dict[str, float | int | str]] = {}
        self._orders: deque[OrderRecord] = deque(maxlen=200)
        self._candles: dict[str, list[Candle]] = {}
        self._quotes: dict[str, QuoteTick] = {}
        self._meta: dict[str, tuple[str, str]] = {}
        self._enable_live_quotes = enable_live_quotes
        self._http = http_client
        self._quote_ttl = quote_ttl_seconds
        self._candle_ttl = candle_ttl_seconds
        self._quote_lock = asyncio.Lock()
        self._candle_locks: dict[str, asyncio.Lock] = {}
        self._quotes_synced_at: float = 0.0
        self._candles_synced_at: dict[str, float] = {}
        self._seed_market_data()

    @property
    def live_quotes_enabled(self) -> bool:
        return self._enable_live_quotes

    async def _fetch_yahoo_chart(
        self,
        client: httpx.AsyncClient,
        symbol: str,
        *,
        range_str: str,
    ) -> tuple[list[Candle], float | None]:
        for suffix in (".KS", ".KQ"):
            ticker = f"{symbol}{suffix}"
            url = (
                f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}"
                f"?range={range_str}&interval=1d"
            )
            try:
                resp = await client.get(url)
                if resp.status_code != 200:
                    continue
                candles, mkt_price = _parse_yahoo_candles(resp.json())
                if candles:
                    return candles, mkt_price
            except Exception:
                continue
        return [], None

    async def refresh_watchlist_quotes(self, *, force: bool = False) -> list[SymbolInfo]:
        """Refresh watchlist quotes from real KRX Yahoo Finance data with TTL caching."""
        if not self._enable_live_quotes:
            return self.list_symbols()

        async with self._quote_lock:
            now_mono = time.monotonic()
            if (
                not force
                and self._quotes_synced_at > 0.0
                and (now_mono - self._quotes_synced_at) < self._quote_ttl
            ):
                return self.list_symbols()

            headers = {"User-Agent": "Mozilla/5.0 (compatible; KiwoomQuantDesk/1.0)"}
            owns_client = self._http is None
            client = self._http or httpx.AsyncClient(
                timeout=6.0, headers=headers, follow_redirects=True
            )
            try:
                results = await asyncio.gather(
                    *(
                        self._fetch_yahoo_chart(client, sym, range_str="10d")
                        for sym, _name, _mkt, _px, _vol in SEEDED_STOCKS
                    )
                )
            finally:
                if owns_client:
                    await client.aclose()

            any_updated = False
            for (sym, name, _mkt, _px, _vol), (candles, mkt_price) in zip(
                SEEDED_STOCKS, results, strict=True
            ):
                if not candles:
                    continue
                latest = candles[-1]
                latest_price = mkt_price if mkt_price is not None else latest.close
                prev_close = candles[-2].close if len(candles) >= 2 else latest_price
                change = round(latest_price - prev_close, 2)
                change_pct = round(
                    (change / prev_close * 100.0) if prev_close > 0 else 0.0, 2
                )
                self._quotes[sym] = QuoteTick(
                    symbol=sym,
                    name=name,
                    price=round(latest_price, 2),
                    change=change,
                    change_pct=change_pct,
                    volume=latest.volume,
                    timestamp=utc_now_iso(),
                )
                if sym in self._candles_synced_at and self._candles.get(sym):
                    last_c = self._candles[sym][-1]
                    if last_c.date == latest.date:
                        self._candles[sym][-1] = last_c.model_copy(
                            update={
                                "close": round(latest_price, 2),
                                "high": max(last_c.high, round(latest_price, 2)),
                                "low": min(last_c.low, round(latest_price, 2)),
                                "volume": max(last_c.volume, latest.volume),
                            }
                        )
                any_updated = True

            if any_updated:
                self._quotes_synced_at = time.monotonic()
            return self.list_symbols()

    async def refresh_symbol_candles(
        self, symbol: str, *, force: bool = False
    ) -> list[Candle]:
        """Fetch and cache up to 2 years of real KRX daily candles for a symbol."""
        self._ensure_symbol(symbol)
        if not self._enable_live_quotes:
            return self._candles[symbol]

        lock = self._candle_locks.setdefault(symbol, asyncio.Lock())
        async with lock:
            last_sync = self._candles_synced_at.get(symbol, 0.0)
            if not force and last_sync > 0.0 and (time.monotonic() - last_sync) < self._candle_ttl:
                return self._candles[symbol]

            headers = {"User-Agent": "Mozilla/5.0 (compatible; KiwoomQuantDesk/1.0)"}
            owns_client = self._http is None
            client = self._http or httpx.AsyncClient(
                timeout=6.0, headers=headers, follow_redirects=True
            )
            try:
                candles, mkt_price = await self._fetch_yahoo_chart(
                    client, symbol, range_str="2y"
                )
            finally:
                if owns_client:
                    await client.aclose()

            if len(candles) >= 10:
                self._candles[symbol] = candles
                latest = candles[-1]
                latest_price = mkt_price if mkt_price is not None else latest.close
                prev_close = candles[-2].close if len(candles) >= 2 else latest_price
                change = round(latest_price - prev_close, 2)
                change_pct = round(
                    (change / prev_close * 100.0) if prev_close > 0 else 0.0, 2
                )
                quote_name = self._meta.get(symbol, (symbol, "KRX"))[0]
                self._quotes[symbol] = QuoteTick(
                    symbol=symbol,
                    name=quote_name,
                    price=round(latest_price, 2),
                    change=change,
                    change_pct=change_pct,
                    volume=latest.volume,
                    timestamp=utc_now_iso(),
                )
                self._candles_synced_at[symbol] = time.monotonic()
            return self._candles[symbol]

    def _seed_market_data(self) -> None:
        dates = _generate_trading_dates(SEED_TRADING_DAYS)
        for idx, (symbol, name, market, base_price, vol) in enumerate(SEEDED_STOCKS):
            self._meta[symbol] = (name, market)
            price = base_price * 0.88
            candles: list[Candle] = []
            for day_i, dt in enumerate(dates):
                cycle = 0.0045 * math.sin((day_i + idx * 7) / 9.5)
                drift = 0.0005 + cycle + self._rng.gauss(0.0, vol * 0.65)
                open_p = _round_krx_tick(price)
                close_p = _round_krx_tick(open_p * (1.0 + drift))
                intraday_span = abs(self._rng.gauss(0.012, 0.005))
                high_p = _round_krx_tick(max(open_p, close_p) * (1.0 + intraday_span))
                low_p = _round_krx_tick(min(open_p, close_p) * (1.0 - intraday_span * 0.9))
                volume = int(
                    800_000 + abs(drift) * 45_000_000 + self._rng.randint(50_000, 350_000)
                )
                candles.append(
                    Candle(
                        date=dt,
                        open=open_p,
                        high=max(high_p, open_p, close_p),
                        low=min(low_p, open_p, close_p),
                        close=close_p,
                        volume=volume,
                    )
                )
                price = close_p
            self._candles[symbol] = candles
            latest = candles[-1]
            prev_close = candles[-2].close
            change = latest.close - prev_close
            change_pct = (change / prev_close * 100.0) if prev_close > 0 else 0.0
            self._quotes[symbol] = QuoteTick(
                symbol=symbol,
                name=name,
                price=latest.close,
                change=round(change, 2),
                change_pct=round(change_pct, 2),
                volume=latest.volume,
                timestamp=utc_now_iso(),
            )

    def _ensure_symbol(self, symbol: str) -> None:
        if symbol in self._quotes:
            return
        if not (len(symbol) == 6 and symbol.isdigit()):
            raise ValueError(f"Invalid 6-digit KRX symbol: {symbol}")
        dates = _generate_trading_dates(SEED_TRADING_DAYS)
        local_rng = random.Random(int(symbol))
        price = _round_krx_tick(local_rng.uniform(15_000, 120_000))
        candles: list[Candle] = []
        for dt in dates:
            open_p = price
            close_p = _round_krx_tick(open_p * (1.0 + local_rng.gauss(0.0004, 0.016)))
            high_p = _round_krx_tick(max(open_p, close_p) * 1.012)
            low_p = _round_krx_tick(min(open_p, close_p) * 0.988)
            candles.append(
                Candle(
                    date=dt,
                    open=open_p,
                    high=max(high_p, open_p, close_p),
                    low=min(low_p, open_p, close_p),
                    close=close_p,
                    volume=local_rng.randint(100_000, 900_000),
                )
            )
            price = close_p
        self._meta[symbol] = (f"종목 {symbol}", "KRX")
        self._candles[symbol] = candles
        latest = candles[-1]
        prev = candles[-2].close
        change = latest.close - prev
        self._quotes[symbol] = QuoteTick(
            symbol=symbol,
            name=f"종목 {symbol}",
            price=latest.close,
            change=round(change, 2),
            change_pct=round((change / prev * 100.0) if prev > 0 else 0.0, 2),
            volume=latest.volume,
        )

    def step_ticks(self) -> list[QuoteTick]:
        """Advance paper quotes by one micro-tick and return updated ticks."""
        updated: list[QuoteTick] = []
        for symbol, quote in list(self._quotes.items()):
            candles = self._candles[symbol]
            prev_close = candles[-2].close if len(candles) >= 2 else quote.price
            shock = self._rng.gauss(0.0, 0.0025)
            new_price = _round_krx_tick(quote.price * (1.0 + shock))
            change = new_price - prev_close
            change_pct = (change / prev_close * 100.0) if prev_close > 0 else 0.0
            new_vol = quote.volume + self._rng.randint(500, 15_000)

            last_candle = candles[-1]
            candles[-1] = last_candle.model_copy(
                update={
                    "close": new_price,
                    "high": max(last_candle.high, new_price),
                    "low": min(last_candle.low, new_price),
                    "volume": new_vol,
                }
            )
            tick = QuoteTick(
                symbol=symbol,
                name=quote.name,
                price=new_price,
                change=round(change, 2),
                change_pct=round(change_pct, 2),
                volume=new_vol,
                timestamp=utc_now_iso(),
            )
            self._quotes[symbol] = tick
            updated.append(tick)
        return updated

    async def get_account_summary(self) -> AccountSummary:
        positions: list[Position] = []
        total_market_value = 0.0
        total_unrealized = 0.0

        for symbol, raw in self._positions.items():
            qty = int(raw["quantity"])
            if qty <= 0:
                continue
            avg_price = float(raw["avg_price"])
            cur_price = self.get_quote(symbol).price
            mkt_val = round(qty * cur_price, 2)
            unrealized = round((cur_price - avg_price) * qty, 2)
            ret_pct = ((cur_price - avg_price) / avg_price * 100.0) if avg_price > 0 else 0.0
            total_market_value += mkt_val
            total_unrealized += unrealized
            positions.append(
                Position(
                    symbol=symbol,
                    name=str(raw["name"]),
                    quantity=qty,
                    avg_price=round(avg_price, 2),
                    current_price=cur_price,
                    market_value=mkt_val,
                    unrealized_pnl=unrealized,
                    return_pct=round(ret_pct, 2),
                )
            )

        cash_rounded = round(self._cash, 2)
        total_equity = round(cash_rounded + total_market_value, 2)
        daily_pnl = round(total_equity - self._daily_start_equity, 2)
        daily_pnl_pct = (
            (daily_pnl / self._daily_start_equity * 100.0)
            if self._daily_start_equity > 0
            else 0.0
        )
        return AccountSummary(
            account_no=self._account_no,
            cash=cash_rounded,
            total_equity=total_equity,
            daily_start_equity=round(self._daily_start_equity, 2),
            daily_pnl=daily_pnl,
            daily_pnl_pct=round(daily_pnl_pct, 2),
            unrealized_pnl=round(total_unrealized, 2),
            positions=positions,
        )

    async def get_daily_candles(self, symbol: str, days: int = 90) -> list[Candle]:
        self._ensure_symbol(symbol)
        if self._enable_live_quotes:
            candles = await self.refresh_symbol_candles(symbol)
        else:
            candles = self._candles[symbol]
        selected = candles[-days:] if days > 0 else candles
        return [c.model_copy() for c in selected]

    async def place_order(self, order: OrderRequest) -> OrderRecord:
        self._ensure_symbol(order.symbol)
        quote = self.get_quote(order.symbol)

        if order.order_type == OrderType.LIMIT:
            assert order.price is not None
            is_marketable = (
                (order.side == OrderSide.BUY and order.price >= quote.price)
                or (order.side == OrderSide.SELL and order.price <= quote.price)
            )
            if not is_marketable:
                # Validate affordability/shares before resting OPEN limit order
                if order.side == OrderSide.BUY and order.price * order.quantity > self._cash:
                    raise InsufficientFundsError("Insufficient paper cash for resting limit order.")
                if order.side == OrderSide.SELL:
                    pos = self._positions.get(order.symbol)
                    held_qty = int(pos["quantity"]) if pos else 0
                    if order.quantity > held_qty:
                        raise InsufficientSharesError(
                            f"Insufficient shares for {order.symbol}: "
                            f"need {order.quantity}, held {held_qty}"
                        )
                record = OrderRecord(
                    order_id=f"PPR-{uuid4().hex[:8].upper()}",
                    client_order_id=order.client_order_id,
                    symbol=order.symbol,
                    symbol_name=quote.name,
                    side=order.side,
                    order_type=order.order_type,
                    quantity=order.quantity,
                    requested_price=order.price,
                    filled_price=0.0,
                    status=OrderStatus.OPEN,
                    message="Resting limit order accepted (awaiting market match)",
                )
                self._orders.appendleft(record)
                return record
            fill_price = quote.price
        else:
            fill_price = quote.price

        notional = fill_price * order.quantity

        if order.side == OrderSide.BUY:
            if notional > self._cash:
                raise InsufficientFundsError(
                    f"Insufficient paper cash: need {notional:,.0f} KRW, "
                    f"available {self._cash:,.0f} KRW"
                )
            self._cash -= notional
            pos = self._positions.get(order.symbol)
            if pos is None:
                self._positions[order.symbol] = {
                    "name": quote.name,
                    "quantity": order.quantity,
                    "avg_price": fill_price,
                }
            else:
                prev_qty = int(pos["quantity"])
                prev_avg = float(pos["avg_price"])
                new_qty = prev_qty + order.quantity
                new_avg = ((prev_qty * prev_avg) + notional) / new_qty
                pos["quantity"] = new_qty
                pos["avg_price"] = new_avg
        else:
            pos = self._positions.get(order.symbol)
            held_qty = int(pos["quantity"]) if pos else 0
            if order.quantity > held_qty:
                raise InsufficientSharesError(
                    f"Insufficient shares for {order.symbol}: "
                    f"need {order.quantity}, held {held_qty}"
                )
            assert pos is not None
            self._cash += notional
            remaining = held_qty - order.quantity
            if remaining == 0:
                self._positions.pop(order.symbol, None)
            else:
                pos["quantity"] = remaining

        record = OrderRecord(
            order_id=f"PPR-{uuid4().hex[:8].upper()}",
            client_order_id=order.client_order_id,
            symbol=order.symbol,
            symbol_name=quote.name,
            side=order.side,
            order_type=order.order_type,
            quantity=order.quantity,
            requested_price=order.price,
            filled_price=fill_price,
            status=OrderStatus.FILLED,
            message="Paper order filled immediately",
        )
        self._orders.appendleft(record)
        return record

    async def cancel_order(
        self, order_id: str, symbol: str = "", quantity: int = 0
    ) -> OrderRecord:
        for idx, existing in enumerate(self._orders):
            if existing.order_id == order_id:
                if existing.status == OrderStatus.FILLED:
                    return existing
                updated = existing.model_copy(
                    update={"status": OrderStatus.CANCELLED, "message": "Cancelled"}
                )
                self._orders[idx] = updated
                return updated
        raise OrderNotFoundError(f"Order {order_id} not found")

    async def list_orders(self) -> list[OrderRecord]:
        return list(self._orders)

    def list_symbols(self) -> list[SymbolInfo]:
        return [
            SymbolInfo(
                symbol=sym,
                name=name,
                market=market,
                quote=self._quotes[sym],
            )
            for sym, name, market, _, _ in SEEDED_STOCKS
        ]

    def get_quote(self, symbol: str) -> QuoteTick:
        self._ensure_symbol(symbol)
        return self._quotes[symbol]
