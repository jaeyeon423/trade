"""Kiwoom Securities REST API adapter (OAuth au10001 + /api/dostk/* TRs)."""

from __future__ import annotations

import asyncio
import time
from collections import deque
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import httpx

from app.broker.base import BrokerClient, BrokerError
from app.broker.rate_limiter import AsyncTokenBucketLimiter
from app.config import LiveTradingDisabledError, Settings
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
    utc_now_iso,
)

KST = ZoneInfo("Asia/Seoul")

DEFAULT_WATCHLIST: tuple[tuple[str, str, str], ...] = (
    ("005930", "삼성전자", "KOSPI"),
    ("000660", "SK하이닉스", "KOSPI"),
    ("035420", "NAVER", "KOSPI"),
    ("035720", "카카오", "KOSPI"),
    ("005380", "현대차", "KOSPI"),
    ("000270", "기아", "KOSPI"),
    ("105560", "KB금융", "KOSPI"),
    ("068270", "셀트리온", "KOSPI"),
)


class KiwoomApiError(BrokerError):
    """Raised when Kiwoom REST API returns an HTTP or TR business error."""


def _safe_signed_float(value: Any, default: float = 0.0) -> float:
    if value is None or value == "":
        return default
    try:
        return float(str(value).replace(",", "").strip())
    except ValueError:
        return default


def _safe_abs_float(value: Any, default: float = 0.0) -> float:
    return abs(_safe_signed_float(value, default))


def _safe_int(value: Any, default: int = 0) -> int:
    return int(round(_safe_abs_float(value, float(default))))


def _normalize_symbol(raw: Any) -> str:
    text = str(raw or "").strip()
    if text.startswith("A") and len(text) == 7 and text[1:].isdigit():
        return text[1:]
    return text


def _format_krx_date(raw: str) -> str:
    digits = "".join(ch for ch in raw if ch.isdigit())
    if len(digits) == 8:
        return f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"
    return raw


class KiwoomRestClient(BrokerClient):
    """Async Kiwoom REST client with OAuth token caching and 5 RPS throttling."""

    def __init__(
        self,
        settings: Settings,
        http_client: httpx.AsyncClient | None = None,
        rate_limiter: AsyncTokenBucketLimiter | None = None,
    ) -> None:
        settings.assert_kiwoom_allowed()
        expected_base = settings.kiwoom_base_url
        if http_client is not None:
            parsed_host = (urlparse(str(http_client.base_url)).hostname or "").lower()
            if parsed_host == "api.kiwoom.com" and not (
                settings.kiwoom_env == "live" and settings.live_trading_enabled
            ):
                raise LiveTradingDisabledError(
                    "Injected http_client targets api.kiwoom.com without dual-flag authorization."
                )

        self._settings = settings
        self._owns_client = http_client is None
        self._http = http_client or httpx.AsyncClient(
            base_url=expected_base,
            timeout=10.0,
        )
        default_limiter = (
            AsyncTokenBucketLimiter(rate=1, per_seconds=0.65)
            if settings.kiwoom_env == "mock"
            else AsyncTokenBucketLimiter(rate=5, per_seconds=1.0)
        )
        self._limiter = rate_limiter or default_limiter
        self._token_lock = asyncio.Lock()
        self._account_lock = asyncio.Lock()
        self._chart_lock = asyncio.Lock()
        self._quote_refresh_lock = asyncio.Lock()
        self._last_quote_refresh_at = 0.0
        self._cached_account: AccountSummary | None = None
        self._account_cached_at = 0.0
        self._candle_cache: dict[str, tuple[float, list[Candle]]] = {}
        self._flow_lock = asyncio.Lock()
        self._flow_cache: dict[str, tuple[float, InvestorFlow]] = {}
        self._token: str | None = None
        self._token_expires_at: datetime | None = None
        self._orders: deque[OrderRecord] = deque(maxlen=200)
        self._daily_start_equity_by_day: dict[str, float] = {}
        self._quotes: dict[str, QuoteTick] = {
            sym: QuoteTick(
                symbol=sym,
                name=name,
                price=0.0,
                change=0.0,
                change_pct=0.0,
                volume=0,
            )
            for sym, name, _ in DEFAULT_WATCHLIST
        }

    async def aclose(self) -> None:
        if self._owns_client:
            await self._http.aclose()

    def _is_token_fresh(self) -> bool:
        if self._token is None or self._token_expires_at is None:
            return False
        return datetime.now(tz=UTC) < self._token_expires_at - timedelta(minutes=5)

    async def _ensure_token(self, *, force_refresh: bool = False) -> str:
        self._settings.assert_kiwoom_allowed()
        if not force_refresh and self._is_token_fresh():
            assert self._token is not None
            return self._token

        async with self._token_lock:
            self._settings.assert_kiwoom_allowed()
            if not force_refresh and self._is_token_fresh():
                assert self._token is not None
                return self._token

            response = None
            for attempt in range(4):
                await self._limiter.acquire()
                try:
                    response = await self._http.post(
                        "/oauth2/token",
                        headers={"Content-Type": "application/json;charset=UTF-8"},
                        json={
                            "grant_type": "client_credentials",
                            "appkey": self._settings.kiwoom_app_key.get_secret_value(),
                            "secretkey": self._settings.kiwoom_secret_key.get_secret_value(),
                        },
                    )
                except httpx.HTTPError as exc:
                    raise KiwoomApiError(f"Kiwoom OAuth network error: {exc}") from exc

                if response.status_code == 429 and attempt < 3:
                    await asyncio.sleep(0.8 * (attempt + 1))
                    continue
                break

            assert response is not None
            if response.status_code >= 400:
                raise KiwoomApiError(f"Kiwoom OAuth failed with HTTP {response.status_code}")

            try:
                body = response.json()
            except ValueError as exc:
                raise KiwoomApiError("Kiwoom OAuth returned invalid JSON") from exc

            token = body.get("token")
            if not token:
                raise KiwoomApiError("Kiwoom OAuth response did not include an access token")

            now_utc = datetime.now(tz=UTC)
            expires_raw = str(body.get("expires_dt", ""))
            expires_at = now_utc + timedelta(hours=12)
            if len(expires_raw) == 14 and expires_raw.isdigit():
                try:
                    # Kiwoom timestamps are KST (Asia/Seoul)
                    parsed_kst = datetime.strptime(expires_raw, "%Y%m%d%H%M%S").replace(
                        tzinfo=KST
                    )
                    expires_at = parsed_kst.astimezone(UTC)
                except ValueError:
                    pass

            self._token = str(token)
            self._token_expires_at = expires_at
            return self._token

    async def _post_tr(
        self, path: str, api_id: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        self._settings.assert_kiwoom_allowed()
        refreshed_token = False
        force_next = False
        for attempt in range(4):
            token = await self._ensure_token(force_refresh=force_next)
            force_next = False
            await self._limiter.acquire()
            try:
                response = await self._http.post(
                    path,
                    headers={
                        "Content-Type": "application/json;charset=UTF-8",
                        "authorization": f"Bearer {token}",
                        "api-id": api_id,
                    },
                    json=payload,
                )
            except httpx.HTTPError as exc:
                raise KiwoomApiError(f"Kiwoom TR {api_id} network error: {exc}") from exc

            if response.status_code == 401 and not refreshed_token:
                self._token = None
                self._token_expires_at = None
                refreshed_token = True
                force_next = True
                continue

            if response.status_code == 429 and attempt < 3:
                await asyncio.sleep(0.8 * (attempt + 1))
                continue

            if response.status_code >= 400:
                raise KiwoomApiError(
                    f"Kiwoom TR {api_id} failed with HTTP {response.status_code}"
                )

            try:
                data = response.json()
            except ValueError as exc:
                raise KiwoomApiError(f"Kiwoom TR {api_id} returned invalid JSON") from exc

            return_code = data.get("return_code", 0)
            if return_code not in (0, "0", None):
                msg = data.get("return_msg", "Unknown TR error")
                raise KiwoomApiError(f"Kiwoom TR {api_id} error ({return_code}): {msg}")
            return data

        raise KiwoomApiError(f"Kiwoom TR {api_id} unauthorized after token refresh")

    async def get_account_summary(self) -> AccountSummary:
        async with self._account_lock:
            now_mono = time.monotonic()
            if (
                self._cached_account is not None
                and (now_mono - self._account_cached_at) < 2.5
            ):
                return self._cached_account

            data = await self._post_tr(
                "/api/dostk/acnt",
                "kt00018",
                {
                    "acnt_no": self._settings.kiwoom_account_no,
                    "qry_tp": "1",
                    "dmst_stex_tp": "KRX",
                },
            )
            if "dnca_tot_amt" in data:
                cash = _safe_signed_float(data.get("dnca_tot_amt"))
            else:
                dep = await self._post_tr(
                    "/api/dostk/acnt",
                    "kt00001",
                    {"qry_tp": "3"},
                )
                cash = _safe_signed_float(
                    dep.get("ord_alow_amt")
                    or dep.get("100stk_ord_alow_amt")
                    or dep.get("entr")
                )

            raw_positions = data.get("acnt_evlt_remn_indv_tot") or []
            positions: list[Position] = []
            total_stock_value = 0.0
            for item in raw_positions:
                qty = _safe_int(item.get("rmnd_qty"))
                if qty <= 0:
                    continue
                avg_price = _safe_abs_float(item.get("pur_pric"))
                cur_price = _safe_abs_float(item.get("cur_prc"))
                mkt_val = qty * cur_price
                total_stock_value += mkt_val
                positions.append(
                    Position(
                        symbol=_normalize_symbol(item.get("stk_cd")),
                        name=str(item.get("stk_nm", "")).strip(),
                        quantity=qty,
                        avg_price=avg_price,
                        current_price=cur_price,
                        market_value=round(mkt_val, 2),
                        unrealized_pnl=_safe_signed_float(item.get("evltv_prft")),
                        return_pct=_safe_signed_float(item.get("prft_rt")),
                    )
                )

            prsm_equity = _safe_signed_float(data.get("prsm_dpst_aset_amt"), default=0.0)
            raw_tot_evlt = _safe_signed_float(data.get("tot_evlt_amt"), default=0.0)
            if prsm_equity > 0:
                total_equity = prsm_equity
            elif "dnca_tot_amt" in data and raw_tot_evlt > 0:
                total_equity = raw_tot_evlt
            else:
                total_equity = cash + total_stock_value
            unrealized_pnl = _safe_signed_float(data.get("tot_evlt_pl"))

            today_kst = datetime.now(tz=KST).date().isoformat()
            if today_kst not in self._daily_start_equity_by_day:
                self._daily_start_equity_by_day[today_kst] = total_equity
            daily_start = self._daily_start_equity_by_day[today_kst]
            daily_pnl = total_equity - daily_start
            daily_pnl_pct = (daily_pnl / daily_start * 100.0) if daily_start > 0 else 0.0

            summary = AccountSummary(
                account_no=self._settings.kiwoom_account_no,
                cash=round(cash, 2),
                total_equity=round(total_equity, 2),
                daily_start_equity=round(daily_start, 2),
                daily_pnl=round(daily_pnl, 2),
                daily_pnl_pct=round(daily_pnl_pct, 2),
                unrealized_pnl=round(unrealized_pnl, 2),
                positions=positions,
            )
            self._cached_account = summary
            self._account_cached_at = time.monotonic()
            return summary

    async def get_daily_candles(self, symbol: str, days: int = 90) -> list[Candle]:
        async with self._chart_lock:
            now_mono = time.monotonic()
            cached_entry = self._candle_cache.get(symbol)
            if cached_entry is not None and (now_mono - cached_entry[0]) < 15.0:
                all_candles = cached_entry[1]
                return (
                    [c.model_copy() for c in all_candles[-days:]]
                    if days > 0
                    else [c.model_copy() for c in all_candles]
                )

            base_dt = datetime.now(tz=KST).strftime("%Y%m%d")
            data = await self._post_tr(
                "/api/dostk/chart",
                "ka10081",
                {
                    "stk_cd": symbol,
                    "base_dt": base_dt,
                    "upd_stkpc_tp": "1",
                },
            )
            rows = data.get("stk_dt_pole_chart_qry") or []
            all_candles = [
                Candle(
                    date=_format_krx_date(str(row.get("dt", ""))),
                    open=_safe_abs_float(row.get("open_pric")),
                    high=_safe_abs_float(row.get("high_pric")),
                    low=_safe_abs_float(row.get("low_pric")),
                    close=_safe_abs_float(row.get("cur_prc")),
                    volume=_safe_int(row.get("trde_qty")),
                )
                for row in rows
            ]
            all_candles.sort(key=lambda c: c.date)
            self._candle_cache[symbol] = (time.monotonic(), all_candles)

            if all_candles and self._quotes.get(symbol, QuoteTick(
                symbol=symbol, name=symbol, price=0.0, change=0.0, change_pct=0.0, volume=0
            )).price == 0.0:
                latest = all_candles[-1]
                prev_close = all_candles[-2].close if len(all_candles) >= 2 else latest.open
                change = latest.close - prev_close
                change_pct = (change / prev_close * 100.0) if prev_close > 0 else 0.0
                existing = self._quotes.get(symbol)
                name = existing.name if existing else symbol
                self._quotes[symbol] = QuoteTick(
                    symbol=symbol,
                    name=name,
                    price=latest.close,
                    change=round(change, 2),
                    change_pct=round(change_pct, 2),
                    volume=latest.volume,
                    timestamp=utc_now_iso(),
                )
            selected = all_candles[-days:] if days > 0 else all_candles
            return [c.model_copy() for c in selected]

    async def fetch_quote(self, symbol: str) -> QuoteTick:
        """Fetch latest stock quote via Kiwoom ka10001 TR and update quote cache."""
        data = await self._post_tr(
            "/api/dostk/stkinfo",
            "ka10001",
            {"stk_cd": symbol},
        )
        existing = self._quotes.get(symbol)
        existing_name = existing.name if existing else symbol
        name = str(data.get("stk_nm") or existing_name).strip()
        price = _safe_abs_float(data.get("cur_prc"))
        change = _safe_signed_float(data.get("pred_pre"))
        change_pct = _safe_signed_float(data.get("flu_rt"))
        volume = _safe_int(data.get("trde_qty"))
        tick = QuoteTick(
            symbol=symbol,
            name=name,
            price=price,
            change=round(change, 2),
            change_pct=round(change_pct, 2),
            volume=volume,
            timestamp=utc_now_iso(),
        )
        self._quotes[symbol] = tick
        return tick

    async def refresh_watchlist_quotes(self, ttl_seconds: float = 15.0) -> list[SymbolInfo]:
        """Refresh watchlist quotes via ka10001 at most once per ttl_seconds."""
        async with self._quote_refresh_lock:
            now = time.monotonic()
            if (now - self._last_quote_refresh_at) >= ttl_seconds:
                for sym, _, _ in DEFAULT_WATCHLIST:
                    try:
                        await self.fetch_quote(sym)
                    except KiwoomApiError:
                        continue
                if all(self._quotes[sym].price > 0 for sym, _, _ in DEFAULT_WATCHLIST):
                    self._last_quote_refresh_at = time.monotonic()
        return self.list_symbols()

    async def get_reference_price(self, symbol: str) -> float:
        """Fetch live quote (ka10001) or daily close fallback for MARKET validation."""
        try:
            quote = await self.fetch_quote(symbol)
            if quote.price > 0:
                return quote.price
        except KiwoomApiError:
            pass
        cached = self._quotes.get(symbol)
        if cached is not None and cached.price > 0:
            return cached.price
        candles = await self.get_daily_candles(symbol, days=2)
        if candles and candles[-1].close > 0:
            return candles[-1].close
        raise KiwoomApiError(f"Unable to resolve reference price for {symbol}")

    async def place_order(self, order: OrderRequest) -> OrderRecord:
        api_id = "kt10000" if order.side == OrderSide.BUY else "kt10001"
        trde_tp = "0" if order.order_type == OrderType.LIMIT else "3"
        ord_uv = str(int(round(order.price))) if order.price is not None else ""
        data = await self._post_tr(
            "/api/dostk/ordr",
            api_id,
            {
                "dmst_stex_tp": "KRX",
                "stk_cd": order.symbol,
                "ord_qty": str(order.quantity),
                "ord_uv": ord_uv,
                "trde_tp": trde_tp,
                "cond_uv": "",
            },
        )
        ord_no = str(data.get("ord_no") or "").strip()
        if not ord_no:
            raise KiwoomApiError("Kiwoom order response missing ord_no")
        existing_quote = self._quotes.get(order.symbol)
        record = OrderRecord(
            order_id=ord_no,
            client_order_id=order.client_order_id,
            symbol=order.symbol,
            symbol_name=existing_quote.name if existing_quote else order.symbol,
            side=order.side,
            order_type=order.order_type,
            quantity=order.quantity,
            requested_price=order.price,
            filled_price=order.price or 0.0,
            status=OrderStatus.OPEN,
            message=str(data.get("return_msg", "Submitted to Kiwoom")),
        )
        self._orders.appendleft(record)
        self._account_cached_at = 0.0
        return record

    async def cancel_order(
        self, order_id: str, symbol: str = "", quantity: int = 0
    ) -> OrderRecord:
        existing = next((o for o in self._orders if o.order_id == order_id), None)
        target_symbol = symbol or (existing.symbol if existing else "")
        target_qty = quantity or (existing.quantity if existing else 0)
        if not target_symbol or target_qty <= 0:
            raise KiwoomApiError(
                f"Cannot cancel order {order_id} without known symbol and positive quantity"
            )
        data = await self._post_tr(
            "/api/dostk/ordr",
            "kt10003",
            {
                "dmst_stex_tp": "KRX",
                "orig_ord_no": order_id,
                "stk_cd": target_symbol,
                "cncl_qty": str(target_qty),
            },
        )
        if existing is not None:
            updated = existing.model_copy(
                update={
                    "status": OrderStatus.CANCELLED,
                    "message": str(data.get("return_msg", "Cancelled")),
                }
            )
            self._orders = deque(
                (updated if o.order_id == order_id else o for o in self._orders),
                maxlen=200,
            )
            self._account_cached_at = 0.0
            return updated
        self._account_cached_at = 0.0
        return OrderRecord(
            order_id=order_id,
            symbol=target_symbol,
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            quantity=target_qty,
            status=OrderStatus.CANCELLED,
            message=str(data.get("return_msg", "Cancelled")),
        )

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
            for sym, name, market in DEFAULT_WATCHLIST
        ]

    def get_quote(self, symbol: str) -> QuoteTick:
        if symbol not in self._quotes:
            return QuoteTick(
                symbol=symbol, name=symbol, price=0.0, change=0.0, change_pct=0.0, volume=0
            )
        return self._quotes[symbol]

    async def get_investor_flow(
        self, symbol: str, *, ttl_seconds: float = 300.0
    ) -> InvestorFlow | None:
        """Fetch recent 3-day foreign and institutional net flows via Kiwoom ka10059."""
        async with self._flow_lock:
            now_mono = time.monotonic()
            cached = self._flow_cache.get(symbol)
            if cached is not None and (now_mono - cached[0]) < ttl_seconds:
                return cached[1]

            dt_str = datetime.now(tz=KST).strftime("%Y%m%d")
            try:
                data = await self._post_tr(
                    "/api/dostk/stkinfo",
                    "ka10059",
                    {
                        "dt": dt_str,
                        "stk_cd": symbol,
                        "amt_qty_tp": "1",
                        "trde_tp": "0",
                        "unit_tp": "1000",
                    },
                )
            except BrokerError:
                return None

            rows = data.get("stk_invsr_orgn") or []
            if not isinstance(rows, list) or not rows:
                return None

            # Skip today's unpopulated pre-market row (both foreign & institution == 0)
            active_rows = [
                r
                for r in rows
                if (
                    _safe_signed_float(r.get("frgnr_invsr")) != 0.0
                    or _safe_signed_float(r.get("orgn")) != 0.0
                )
            ]
            top_rows = (active_rows or rows)[:3]
            f_1d = _safe_signed_float(top_rows[0].get("frgnr_invsr"))
            i_1d = _safe_signed_float(top_rows[0].get("orgn"))
            f_3d = sum(_safe_signed_float(r.get("frgnr_invsr")) for r in top_rows)
            i_3d = sum(_safe_signed_float(r.get("orgn")) for r in top_rows)

            if f_3d > 0 and i_3d > 0:
                flow_score = 0.8
                tag = "동반 순매수"
            elif f_3d < 0 and i_3d < 0:
                flow_score = -0.8
                tag = "동반 순매도"
            elif (f_3d + i_3d) > 0:
                flow_score = 0.35
                tag = "순매수 우위"
            elif (f_3d + i_3d) < 0:
                flow_score = -0.35
                tag = "순매도 우위"
            else:
                flow_score = 0.0
                tag = "중립"

            flow = InvestorFlow(
                symbol=symbol,
                date=_format_krx_date(str(top_rows[0].get("dt") or dt_str)),
                foreign_net_1d=round(f_1d, 0),
                institution_net_1d=round(i_1d, 0),
                foreign_net_3d=round(f_3d, 0),
                institution_net_3d=round(i_3d, 0),
                flow_score=flow_score,
                summary=f"외국인 3일 {f_3d:+,.0f} / 기관 3일 {i_3d:+,.0f} ({tag})",
            )
            self._flow_cache[symbol] = (time.monotonic(), flow)
            return flow
