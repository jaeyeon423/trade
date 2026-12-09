"""Pydantic v2 schemas shared across broker, risk, strategy, backtest, and FastAPI layers."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator


def utc_now_iso() -> str:
    return datetime.now(tz=UTC).isoformat()


class OrderSide(StrEnum):
    BUY = "BUY"
    SELL = "SELL"


class OrderType(StrEnum):
    LIMIT = "LIMIT"
    MARKET = "MARKET"


class OrderStatus(StrEnum):
    OPEN = "OPEN"
    FILLED = "FILLED"
    CANCELLED = "CANCELLED"
    REJECTED = "REJECTED"


class StrategyName(StrEnum):
    SMA_CROSSOVER = "sma_crossover"
    RSI_MEAN_REVERSION = "rsi_mean_reversion"


class OrderRequest(BaseModel):
    symbol: str = Field(..., pattern=r"^\d{6}$", description="6-digit KRX stock code")
    side: OrderSide
    order_type: OrderType = OrderType.MARKET
    quantity: int = Field(..., gt=0, le=1_000_000)
    price: float | None = Field(default=None, gt=0)
    client_order_id: str | None = Field(default=None, max_length=64)

    @field_validator("price")
    @classmethod
    def _validate_limit_price(cls, value: float | None, info: Any) -> float | None:
        order_type = info.data.get("order_type")
        if order_type == OrderType.LIMIT and (value is None or value <= 0):
            raise ValueError("Limit orders require a positive price.")
        return value


class OrderRecord(BaseModel):
    order_id: str
    client_order_id: str | None = None
    symbol: str
    symbol_name: str = ""
    side: OrderSide
    order_type: OrderType
    quantity: int
    requested_price: float | None = None
    filled_price: float = 0.0
    status: OrderStatus
    message: str = ""
    created_at: str = Field(default_factory=utc_now_iso)


class Position(BaseModel):
    symbol: str
    name: str
    quantity: int
    avg_price: float
    current_price: float
    market_value: float
    unrealized_pnl: float
    return_pct: float


class AccountSummary(BaseModel):
    account_no: str
    cash: float
    total_equity: float
    daily_start_equity: float
    daily_pnl: float
    daily_pnl_pct: float
    unrealized_pnl: float
    positions: list[Position] = Field(default_factory=list)


class Candle(BaseModel):
    date: str
    open: float
    high: float
    low: float
    close: float
    volume: int
    sma20: float | None = None
    sma60: float | None = None
    rsi14: float | None = None


class QuoteTick(BaseModel):
    symbol: str
    name: str
    price: float
    change: float
    change_pct: float
    volume: int
    timestamp: str = Field(default_factory=utc_now_iso)


class SymbolInfo(BaseModel):
    symbol: str
    name: str
    market: str = "KOSPI"
    quote: QuoteTick


class RiskStatus(BaseModel):
    kill_switch_active: bool
    kill_switch_reason: str = ""
    max_single_order_krw: float
    max_daily_loss_pct: float
    max_position_weight_pct: float


class KillSwitchRequest(BaseModel):
    active: bool
    reason: str = Field(default="Manual toggle", max_length=200)


class BotStartRequest(BaseModel):
    strategy: StrategyName = StrategyName.SMA_CROSSOVER
    symbols: list[str] = Field(default_factory=lambda: ["005930"], min_length=1, max_length=20)
    order_qty: int = Field(default=5, gt=0, le=10_000)
    interval_seconds: float = Field(default=5.0, ge=0.5, le=3600.0)
    short_window: int = Field(default=5, ge=2, le=100)
    long_window: int = Field(default=20, ge=3, le=250)
    rsi_period: int = Field(default=14, ge=2, le=100)
    rsi_oversold: float = Field(default=30.0, gt=0.0, lt=50.0)
    rsi_overbought: float = Field(default=70.0, gt=50.0, lt=100.0)

    @field_validator("symbols")
    @classmethod
    def _validate_symbols(cls, values: list[str]) -> list[str]:
        import re

        for sym in values:
            if not re.fullmatch(r"\d{6}", sym):
                raise ValueError(f"Invalid 6-digit KRX symbol: {sym}")
        return values


class BotEvaluationEvent(BaseModel):
    timestamp: str = Field(default_factory=utc_now_iso)
    symbol: str
    strategy: str
    signal: Literal[-1, 0, 1]
    action: str
    detail: str


class BotStatus(BaseModel):
    running: bool
    strategy: StrategyName = StrategyName.SMA_CROSSOVER
    symbols: list[str] = Field(default_factory=list)
    order_qty: int = 5
    interval_seconds: float = 5.0
    last_evaluated_at: str | None = None
    recent_events: list[BotEvaluationEvent] = Field(default_factory=list)


class BacktestRequest(BaseModel):
    symbol: str = Field(default="005930", pattern=r"^\d{6}$")
    strategy: StrategyName = StrategyName.SMA_CROSSOVER
    days: int = Field(default=180, ge=30, le=500)
    initial_capital: float = Field(default=10_000_000.0, gt=0)
    short_window: int = Field(default=5, ge=2, le=100)
    long_window: int = Field(default=20, ge=3, le=250)
    rsi_period: int = Field(default=14, ge=2, le=100)
    rsi_oversold: float = Field(default=30.0, gt=0.0, lt=50.0)
    rsi_overbought: float = Field(default=70.0, gt=50.0, lt=100.0)
    commission_rate: float = Field(default=0.00015, ge=0.0, le=0.05)
    sell_tax_rate: float = Field(default=0.0015, ge=0.0, le=0.05)
    slippage_bps: float = Field(default=5.0, ge=0.0, le=200.0)


class EquityPoint(BaseModel):
    date: str
    equity: float
    drawdown_pct: float


class BacktestTrade(BaseModel):
    entry_date: str
    exit_date: str
    entry_price: float
    exit_price: float
    quantity: int
    pnl: float
    return_pct: float


class BacktestResult(BaseModel):
    symbol: str
    strategy: StrategyName
    initial_capital: float
    final_equity: float
    total_return_pct: float
    cagr_pct: float
    max_drawdown_pct: float
    sharpe_ratio: float
    win_rate_pct: float
    total_trades: int
    equity_curve: list[EquityPoint]
    trades: list[BacktestTrade]


class HealthResponse(BaseModel):
    status: str = "ok"
    broker_mode: str
    kiwoom_env: str
    kill_switch_active: bool
    bot_running: bool
