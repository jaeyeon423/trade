"""Kiwoom Securities REST API adapter (OAuth au10001 + /api/dostk/* TRs)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from app.broker.base import BrokerClient, BrokerError
from app.broker.rate_limiter import AsyncTokenBucketLimiter
from app.config import Settings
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

DEFAULT_WATCHLIST: tuple[tuple[str, str, str], ...] = (
    ("005930", "삼성전자", "KOSPI"),
    ("000660", "SK하이닉스", "KOSPI"),
    ("035420", "NAVER", "KOSPI"),
    ("035720", "카카오", "KOSPI"),
)


class KiwoomApiError(BrokerError):
    """Raised when Kiwoom REST API returns an HTTP or TR business error."""


def _safe_float(value: Any, default: float = 0.0) -> float:
    if value is None or value == "":
        return default
    try:
        return abs(float(str(value).replace(",", "").strip()))
    except ValueError:
        return default


def _safe_signed_float(value: Any, default: float = 0.0) -> float:
    if value is None or value == "":
        return default
    try:
        return float(str(value).replace(",", "").strip())
    except ValueError:
        return default


def _safe_int(value: Any, default: int = 0) -> int:
    return int(round(_safe_float(value, float(default))))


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
        self._settings = settings
        self._owns_client = http_client is None
        self._http = http_client or httpx.AsyncClient(
            base_url=settings.kiwoom_base_url,
            timeout=10.0,
        )
        self._limiter = rate_limiter or AsyncTokenBucketLimiter(rate=5, per_seconds=1.0)
        self._token: str | None = None
        self._token_expires_at: datetime | None = None
        self._orders: list[OrderRecord] = []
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

    async def _ensure_token(self) -> str:
        now = datetime.now(tz=UTC)
        if (
            self._token is not None
            and self._token_expires_at is not None
            and now < self._token_expires_at - timedelta(minutes=5)
        ):
            return self._token

        self._settings.assert_kiwoom_allowed()
        await self._limiter.acquire()
        response = await self._http.post(
            "/oauth2/token",
            headers={"Content-Type": "application/json;charset=UTF-8"},
            json={
                "grant_type": "client_credentials",
                "appkey": self._settings.kiwoom_app_key,
                "secretkey": self._settings.kiwoom_secret_key,
            },
        )
        if response.status_code >= 400:
            raise KiwoomApiError(f"Kiwoom OAuth failed with HTTP {response.status_code}")

        body = response.json()
        token = body.get("token")
        if not token:
            raise KiwoomApiError("Kiwoom OAuth response did not include an access token")

        expires_raw = str(body.get("expires_dt", ""))
        expires_at = now + timedelta(hours=12)
        if len(expires_raw) == 14 and expires_raw.isdigit():
            try:
                parsed = datetime.strptime(expires_raw, "%Y%m%d%H%M%S").replace(tzinfo=UTC)
                expires_at = parsed
            except ValueError:
                pass

        self._token = str(token)
        self._token_expires_at = expires_at
        return self._token

    async def _post_tr(
        self, path: str, api_id: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        token = await self._ensure_token()
        await self._limiter.acquire()
        response = await self._http.post(
            path,
            headers={
                "Content-Type": "application/json;charset=UTF-8",
                "authorization": f"Bearer {token}",
                "api-id": api_id,
            },
            json=payload,
        )
        if response.status_code >= 400:
            raise KiwoomApiError(
                f"Kiwoom TR {api_id} failed with HTTP {response.status_code}"
            )
        data = response.json()
        return_code = data.get("return_code", 0)
        if return_code not in (0, "0", None):
            msg = data.get("return_msg", "Unknown TR error")
            raise KiwoomApiError(f"Kiwoom TR {api_id} error ({return_code}): {msg}")
        return data

    async def get_account_summary(self) -> AccountSummary:
        data = await self._post_tr(
            "/api/dostk/acnt",
            "kt00018",
            {
                "acnt_no": self._settings.kiwoom_account_no,
                "qry_tp": "1",
                "dmst_stex_tp": "KRX",
            },
        )
        cash = _safe_float(data.get("dnca_tot_amt"))
        total_equity = _safe_float(data.get("tot_evlt_amt"), default=cash)
        unrealized_pnl = _safe_signed_float(data.get("tot_evlt_pl"))
        raw_positions = data.get("acnt_evlt_remn_indv_tot") or []
        positions: list[Position] = []
        for item in raw_positions:
            qty = _safe_int(item.get("rmnd_qty"))
            if qty <= 0:
                continue
            avg_price = _safe_float(item.get("pur_pric"))
            cur_price = _safe_float(item.get("cur_prc"))
            positions.append(
                Position(
                    symbol=str(item.get("stk_cd", "")).strip(),
                    name=str(item.get("stk_nm", "")).strip(),
                    quantity=qty,
                    avg_price=avg_price,
                    current_price=cur_price,
                    market_value=qty * cur_price,
                    unrealized_pnl=_safe_signed_float(item.get("evltv_prft")),
                    return_pct=_safe_signed_float(item.get("prft_rt")),
                )
            )
        daily_start = total_equity - unrealized_pnl if total_equity > 0 else cash
        daily_pnl_pct = (unrealized_pnl / daily_start * 100.0) if daily_start > 0 else 0.0
        return AccountSummary(
            account_no=self._settings.kiwoom_account_no,
            cash=cash,
            total_equity=total_equity,
            daily_start_equity=daily_start,
            daily_pnl=unrealized_pnl,
            daily_pnl_pct=round(daily_pnl_pct, 2),
            unrealized_pnl=unrealized_pnl,
            positions=positions,
        )

    async def get_daily_candles(self, symbol: str, days: int = 90) -> list[Candle]:
        base_dt = datetime.now(tz=UTC).strftime("%Y%m%d")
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
        candles = [
            Candle(
                date=_format_krx_date(str(row.get("dt", ""))),
                open=_safe_float(row.get("open_pric")),
                high=_safe_float(row.get("high_pric")),
                low=_safe_float(row.get("low_pric")),
                close=_safe_float(row.get("cur_prc")),
                volume=_safe_int(row.get("trde_qty")),
            )
            for row in rows
        ]
        candles.sort(key=lambda c: c.date)
        if days > 0:
            candles = candles[-days:]
        if candles:
            latest = candles[-1]
            prev_close = candles[-2].close if len(candles) >= 2 else latest.open
            change = latest.close - prev_close
            change_pct = (change / prev_close * 100.0) if prev_close > 0 else 0.0
            name = self._quotes.get(
                symbol,
                QuoteTick(symbol=symbol, name=symbol, price=0, change=0, change_pct=0, volume=0),
            ).name
            self._quotes[symbol] = QuoteTick(
                symbol=symbol,
                name=name,
                price=latest.close,
                change=round(change, 2),
                change_pct=round(change_pct, 2),
                volume=latest.volume,
                timestamp=utc_now_iso(),
            )
        return candles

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
        ord_no = str(data.get("ord_no") or f"KWM-{len(self._orders) + 1:04d}")
        record = OrderRecord(
            order_id=ord_no,
            client_order_id=order.client_order_id,
            symbol=order.symbol,
            symbol_name=self._quotes.get(
                order.symbol,
                QuoteTick(
                    symbol=order.symbol,
                    name=order.symbol,
                    price=0,
                    change=0,
                    change_pct=0,
                    volume=0,
                ),
            ).name,
            side=order.side,
            order_type=order.order_type,
            quantity=order.quantity,
            requested_price=order.price,
            filled_price=order.price or 0.0,
            status=OrderStatus.OPEN,
            message=str(data.get("return_msg", "Submitted to Kiwoom")),
        )
        self._orders.insert(0, record)
        return record

    async def cancel_order(
        self, order_id: str, symbol: str = "", quantity: int = 0
    ) -> OrderRecord:
        existing = next((o for o in self._orders if o.order_id == order_id), None)
        target_symbol = symbol or (existing.symbol if existing else "")
        target_qty = quantity or (existing.quantity if existing else 0)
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
            self._orders = [updated if o.order_id == order_id else o for o in self._orders]
            return updated
        return OrderRecord(
            order_id=order_id,
            symbol=target_symbol or "000000",
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            quantity=max(target_qty, 1),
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
