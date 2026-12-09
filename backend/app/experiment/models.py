"""Pydantic v2 models for the 30-day Kiwoom mock-investment experiment loop."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from app.models.schemas import StrategyName, utc_now_iso

KOSPI8_SYMBOLS: tuple[tuple[str, str], ...] = (
    ("005930", "삼성전자"),
    ("000660", "SK하이닉스"),
    ("035420", "NAVER"),
    ("035720", "카카오"),
    ("005380", "현대차"),
    ("000270", "기아"),
    ("105560", "KB금융"),
    ("068270", "셀트리온"),
)

KOSPI8_NAME_MAP: dict[str, str] = dict(KOSPI8_SYMBOLS)


class ExperimentConfig(BaseModel):
    experiment_id: str = "mock-30d"
    start_date: str
    end_date: str
    symbols: list[str] = Field(default_factory=lambda: [code for code, _ in KOSPI8_SYMBOLS])
    strategy: StrategyName = StrategyName.NEWS_CATALYST
    short_window: int = Field(default=5, ge=2, le=100)
    long_window: int = Field(default=20, ge=3, le=250)
    rsi_period: int = Field(default=14, ge=2, le=100)
    rsi_oversold: float = Field(default=30.0, gt=0.0, lt=50.0)
    rsi_overbought: float = Field(default=70.0, gt=50.0, lt=100.0)
    breakout_k: float = Field(default=0.5, ge=0.1, le=1.5)
    use_noise_filter: bool = True
    momentum_window: int = Field(default=60, ge=10, le=250)
    trend_ma_window: int = Field(default=20, ge=5, le=250)
    learning_window_days: int = Field(default=60, ge=30, le=240)
    news_buy_threshold: float = Field(default=0.22, ge=0.05, le=0.60)
    news_sell_threshold: float = Field(default=-0.22, ge=-0.60, le=-0.05)
    news_weight: float = Field(default=0.40, ge=0.15, le=0.70)
    flow_weight: float = Field(default=0.25, ge=0.0, le=0.50)
    global_weight: float = Field(default=0.20, ge=0.05, le=0.50)
    price_weight: float = Field(default=0.15, ge=0.05, le=0.50)
    use_regime_filter: bool = True
    use_global_intel: bool = True
    use_investor_flow: bool = True
    stop_loss_atr_mult: float = Field(default=2.0, ge=0.0, le=10.0)
    trailing_stop_atr_mult: float = Field(default=2.5, ge=0.0, le=10.0)
    target_volatility_pct: float = Field(default=15.0, ge=0.0, le=100.0)
    per_symbol_max_weight_pct: float = Field(default=15.0, gt=0.0, le=40.0)
    auto_tune: bool = True
    min_days_between_strategy_switch: int = Field(default=3, ge=1, le=30)


class DailySnapshot(BaseModel):
    date: str
    day_number: int
    strategy: StrategyName
    total_equity: float
    cash: float
    unrealized_pnl: float
    daily_return_pct: float
    cumulative_return_pct: float
    benchmark_cum_return_pct: float
    alpha_pct: float
    mdd_pct: float
    open_positions_count: int
    trades_today: int


class TuningRecord(BaseModel):
    date: str
    action: Literal["KEEP", "TUNE_PARAMS", "SWITCH_STRATEGY", "DEFENSE_TIGHTEN"]
    previous_strategy: StrategyName
    new_strategy: StrategyName
    changes: dict[str, dict[str, Any]] = Field(default_factory=dict)
    reason: str
    evidence_oos_sharpe: float
    evidence_overfit_risk: str


class TradeActionLog(BaseModel):
    timestamp: str = Field(default_factory=utc_now_iso)
    date: str
    symbol: str
    symbol_name: str
    action: str
    quantity: int = 0
    price: float = 0.0
    order_id: str = ""
    detail: str = ""


class ExperimentState(BaseModel):
    initial_equity: float = 0.0
    peak_equity: float = 0.0
    benchmark_base_prices: dict[str, float] = Field(default_factory=dict)
    position_peaks: dict[str, float] = Field(default_factory=dict)
    last_strategy_switch_date: str | None = None
    executed_order_keys: list[str] = Field(default_factory=list)
    daily_snapshots: list[DailySnapshot] = Field(default_factory=list)
    trade_logs: list[TradeActionLog] = Field(default_factory=list)
    tuning_history: list[TuningRecord] = Field(default_factory=list)
