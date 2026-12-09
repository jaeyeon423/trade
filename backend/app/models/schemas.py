"""Pydantic v2 schemas shared across broker, risk, strategy, backtest, and FastAPI layers."""

from __future__ import annotations

import math
import re
from datetime import UTC, datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

KRX_CODE_RE = re.compile(r"^\d{6}$")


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
    VOLATILITY_BREAKOUT = "volatility_breakout"
    DUAL_MOMENTUM = "dual_momentum"
    NEWS_CATALYST = "news_catalyst"


class OrderRequest(BaseModel):
    symbol: str = Field(..., pattern=r"^\d{6}$", description="6-digit KRX stock code")
    side: OrderSide
    order_type: OrderType = OrderType.MARKET
    quantity: int = Field(..., gt=0, le=1_000_000)
    price: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    client_order_id: str | None = Field(default=None, min_length=1, max_length=64)

    @model_validator(mode="after")
    def _validate_order_price_rules(self) -> OrderRequest:
        if self.order_type == OrderType.LIMIT:
            if self.price is None or not math.isfinite(self.price) or self.price < 1.0:
                raise ValueError("Limit orders require a finite price of at least 1 KRW.")
        elif self.order_type == OrderType.MARKET and self.price is not None:
            raise ValueError("Market orders must not specify a price.")
        return self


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
    interval_seconds: float = Field(default=5.0, ge=0.5, le=3600.0, allow_inf_nan=False)
    short_window: int = Field(default=5, ge=2, le=100)
    long_window: int = Field(default=20, ge=3, le=250)
    rsi_period: int = Field(default=14, ge=2, le=100)
    rsi_oversold: float = Field(default=30.0, gt=0.0, lt=50.0, allow_inf_nan=False)
    rsi_overbought: float = Field(default=70.0, gt=50.0, lt=100.0, allow_inf_nan=False)
    breakout_k: float = Field(default=0.5, ge=0.1, le=1.5, allow_inf_nan=False)
    use_noise_filter: bool = True
    momentum_window: int = Field(default=60, ge=10, le=250)
    trend_ma_window: int = Field(default=60, ge=5, le=250)
    use_regime_filter: bool = False
    use_global_intel: bool = True
    stop_loss_atr_mult: float = Field(default=0.0, ge=0.0, le=10.0, allow_inf_nan=False)
    trailing_stop_atr_mult: float = Field(default=0.0, ge=0.0, le=10.0, allow_inf_nan=False)
    target_volatility_pct: float = Field(default=0.0, ge=0.0, le=100.0, allow_inf_nan=False)

    @field_validator("symbols")
    @classmethod
    def _validate_symbols(cls, values: list[str]) -> list[str]:
        seen: set[str] = set()
        deduped: list[str] = []
        for sym in values:
            if not KRX_CODE_RE.fullmatch(sym):
                raise ValueError(f"Invalid 6-digit KRX symbol: {sym}")
            if sym not in seen:
                seen.add(sym)
                deduped.append(sym)
        return deduped

    @model_validator(mode="after")
    def _validate_windows(self) -> BotStartRequest:
        if self.short_window >= self.long_window:
            raise ValueError("short_window must be strictly less than long_window.")
        if self.rsi_oversold >= self.rsi_overbought:
            raise ValueError("rsi_oversold must be strictly less than rsi_overbought.")
        return self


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
    use_regime_filter: bool = False
    use_global_intel: bool = True
    stop_loss_atr_mult: float = 0.0
    trailing_stop_atr_mult: float = 0.0
    target_volatility_pct: float = 0.0
    last_evaluated_at: str | None = None
    recent_events: list[BotEvaluationEvent] = Field(default_factory=list)


class BacktestRequest(BaseModel):
    symbol: str = Field(default="005930", pattern=r"^\d{6}$")
    strategy: StrategyName = StrategyName.SMA_CROSSOVER
    days: int = Field(default=180, ge=30, le=500)
    initial_capital: float = Field(default=10_000_000.0, gt=0, allow_inf_nan=False)
    short_window: int = Field(default=5, ge=2, le=100)
    long_window: int = Field(default=20, ge=3, le=250)
    rsi_period: int = Field(default=14, ge=2, le=100)
    rsi_oversold: float = Field(default=30.0, gt=0.0, lt=50.0, allow_inf_nan=False)
    rsi_overbought: float = Field(default=70.0, gt=50.0, lt=100.0, allow_inf_nan=False)
    breakout_k: float = Field(default=0.5, ge=0.1, le=1.5, allow_inf_nan=False)
    use_noise_filter: bool = True
    momentum_window: int = Field(default=60, ge=10, le=250)
    trend_ma_window: int = Field(default=60, ge=5, le=250)
    use_regime_filter: bool = False
    stop_loss_atr_mult: float = Field(default=0.0, ge=0.0, le=10.0, allow_inf_nan=False)
    trailing_stop_atr_mult: float = Field(default=0.0, ge=0.0, le=10.0, allow_inf_nan=False)
    target_volatility_pct: float = Field(default=0.0, ge=0.0, le=100.0, allow_inf_nan=False)
    commission_rate: float = Field(default=0.00015, ge=0.0, le=0.05, allow_inf_nan=False)
    sell_tax_rate: float = Field(default=0.0015, ge=0.0, le=0.05, allow_inf_nan=False)
    slippage_bps: float = Field(default=5.0, ge=0.0, le=200.0, allow_inf_nan=False)

    @model_validator(mode="after")
    def _validate_windows(self) -> BacktestRequest:
        if self.short_window >= self.long_window:
            raise ValueError("short_window must be strictly less than long_window.")
        if self.rsi_oversold >= self.rsi_overbought:
            raise ValueError("rsi_oversold must be strictly less than rsi_overbought.")
        return self


class EquityPoint(BaseModel):
    date: str
    equity: float
    drawdown_pct: float
    benchmark_equity: float | None = None


class BacktestTrade(BaseModel):
    entry_date: str
    exit_date: str
    entry_price: float
    exit_price: float
    quantity: int
    pnl: float
    return_pct: float
    exit_reason: str = "SIGNAL"


class BacktestResult(BaseModel):
    symbol: str
    strategy: StrategyName
    initial_capital: float
    final_equity: float
    total_return_pct: float
    benchmark_return_pct: float = 0.0
    excess_return_pct: float = 0.0
    cagr_pct: float
    max_drawdown_pct: float
    sharpe_ratio: float
    calmar_ratio: float = 0.0
    profit_factor: float = 0.0
    win_rate_pct: float
    avg_win_pct: float = 0.0
    avg_loss_pct: float = 0.0
    expectancy_pct: float = 0.0
    total_trades: int
    stopped_out_trades: int = 0
    equity_curve: list[EquityPoint]
    trades: list[BacktestTrade]


class WalkForwardRequest(BacktestRequest):
    n_splits: int = Field(default=3, ge=2, le=5)


class WalkForwardFold(BaseModel):
    fold: int
    train_start: str
    train_end: str
    test_start: str
    test_end: str
    selected_params: dict[str, float | int | bool]
    in_sample_return_pct: float
    in_sample_sharpe: float
    out_of_sample_return_pct: float
    out_of_sample_benchmark_pct: float
    out_of_sample_sharpe: float
    out_of_sample_mdd_pct: float
    out_of_sample_trades: int


class WalkForwardResult(BaseModel):
    symbol: str
    strategy: StrategyName
    n_splits: int
    avg_in_sample_sharpe: float
    avg_out_of_sample_sharpe: float
    combined_oos_return_pct: float
    combined_oos_benchmark_pct: float
    combined_oos_excess_pct: float
    worst_oos_mdd_pct: float
    total_oos_trades: int
    overfit_risk: Literal["LOW", "MODERATE", "HIGH"]
    verdict_summary: str
    folds: list[WalkForwardFold]


class StrategyCompareRequest(BaseModel):
    symbol: str = Field(default="005930", pattern=r"^\d{6}$")
    days: int = Field(default=240, ge=60, le=500)
    initial_capital: float = Field(default=10_000_000.0, gt=0, allow_inf_nan=False)
    use_regime_filter: bool = True
    stop_loss_atr_mult: float = Field(default=2.0, ge=0.0, le=10.0, allow_inf_nan=False)
    trailing_stop_atr_mult: float = Field(default=2.5, ge=0.0, le=10.0, allow_inf_nan=False)
    target_volatility_pct: float = Field(default=15.0, ge=0.0, le=100.0, allow_inf_nan=False)
    commission_rate: float = Field(default=0.00015, ge=0.0, le=0.05, allow_inf_nan=False)
    sell_tax_rate: float = Field(default=0.0015, ge=0.0, le=0.05, allow_inf_nan=False)
    slippage_bps: float = Field(default=5.0, ge=0.0, le=200.0, allow_inf_nan=False)


class StrategyCompareEntry(BaseModel):
    strategy: StrategyName
    label: str
    total_return_pct: float
    benchmark_return_pct: float
    excess_return_pct: float
    cagr_pct: float
    max_drawdown_pct: float
    sharpe_ratio: float
    calmar_ratio: float
    profit_factor: float
    win_rate_pct: float
    expectancy_pct: float
    total_trades: int
    stopped_out_trades: int
    score: float


class StrategyCompareResult(BaseModel):
    symbol: str
    days: int
    benchmark_return_pct: float
    recommended_strategy: StrategyName
    entries: list[StrategyCompareEntry]


class HealthResponse(BaseModel):
    status: str = "ok"
    broker_mode: str
    kiwoom_env: str
    kill_switch_active: bool
    bot_running: bool
