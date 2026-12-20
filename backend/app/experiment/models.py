"""Pydantic v2 models for the 30-day Kiwoom mock-investment experiment loop."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from app.market_intel.models import GlobalIntelSnapshot
from app.models.schemas import Position, StrategyName, utc_now_iso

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
    execution_mode: Literal["kiwoom_mock", "hybrid_local"] = "kiwoom_mock"
    local_initial_cash: float = Field(default=100_000_000.0, gt=0.0)
    max_single_order_krw: float | None = Field(default=None, gt=0.0)
    caution_size_multiplier: float = Field(default=0.5, ge=0.25, le=1.0)
    allow_scale_in: bool = False
    max_intraday_chase_pct: float = Field(default=1.5, ge=0.5, le=10.0)
    calibration_interval_days: int = Field(default=5, ge=1, le=20)
    calibration_window_days: int = Field(default=5, ge=1, le=20)
    eod_flatten: bool = False
    eod_entry_cutoff_hhmm: str | None = Field(default=None, pattern=r"^\d{2}:\d{2}$")
    eod_flatten_hhmm: str = Field(default="15:05", pattern=r"^\d{2}:\d{2}$")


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


class PreMarketStockPlan(BaseModel):
    symbol: str
    name: str
    current_price: float
    category: Literal["BUY_CANDIDATE", "WATCH", "AVOID_OR_SELL"]
    composite_score: float
    news_score: float
    flow_score: float | None = None
    global_score: float = 0.0
    price_score: float = 0.0
    atr_stop_price: float = 0.0
    rationale: str
    top_headline: str = ""


class PreMarketStrategyPlan(BaseModel):
    date: str
    generated_at: str = Field(default_factory=utc_now_iso)
    market_stance: Literal[
        "AGGRESSIVE",
        "SELECTIVE_BUY",
        "CAUTIOUS_WATCH",
        "DEFENSIVE_HOLD",
    ]
    stance_label: str
    headline_summary: str
    key_macro_drivers: list[str] = Field(default_factory=list)
    buy_candidates: list[PreMarketStockPlan] = Field(default_factory=list)
    watch_list: list[PreMarketStockPlan] = Field(default_factory=list)
    avoid_or_sell_list: list[PreMarketStockPlan] = Field(default_factory=list)
    execution_rules: list[str] = Field(default_factory=list)
    carried_over_lessons: list[str] = Field(default_factory=list)
    previous_review_grade: str = ""


class StockPostMortem(BaseModel):
    symbol: str
    name: str
    planned_category: Literal["BUY_CANDIDATE", "WATCH", "AVOID_OR_SELL"]
    executed_action: str
    planned_price: float
    entry_price: float | None = None
    close_price: float
    intraday_return_pct: float
    trade_return_pct: float | None = None
    verdict: Literal["HIT", "PARTIAL", "MISS_LOSS", "MISS_OPPORTUNITY", "NEUTRAL"]
    verdict_label: str
    expected_composite: float
    news_score: float = 0.0
    flow_score: float | None = None
    global_score: float = 0.0
    price_score: float = 0.0
    mismatch_cause: str


class FactorDiagnostic(BaseModel):
    factor: Literal["news", "flow", "global", "price"]
    label: str
    current_weight: float
    next_weight: float
    directional_hit_rate_pct: float
    alignment_score: float
    sample_count: int
    diagnosis: str


class DailyPostMortem(BaseModel):
    date: str
    day_number: int
    overall_grade: Literal["A", "B", "C", "D"]
    verdict_summary: str
    hit_rate_pct: float
    buy_candidates_avg_return_pct: float | None = None
    avoid_list_avg_return_pct: float | None = None
    universe_avg_return_pct: float = 0.0
    selection_spread_pct: float | None = None
    executed_buys_avg_return_pct: float | None = None
    stock_reviews: list[StockPostMortem] = Field(default_factory=list)
    factor_diagnostics: list[FactorDiagnostic] = Field(default_factory=list)
    root_causes: list[str] = Field(default_factory=list)
    tomorrow_reflections: list[str] = Field(default_factory=list)
    parameter_updates: dict[str, dict[str, Any]] = Field(default_factory=dict)


class ExperimentState(BaseModel):
    initial_equity: float = 0.0
    peak_equity: float = 0.0
    benchmark_base_prices: dict[str, float] = Field(default_factory=dict)
    position_peaks: dict[str, float] = Field(default_factory=dict)
    last_strategy_switch_date: str | None = None
    last_calibration_date: str | None = None
    latest_premarket_plan: PreMarketStrategyPlan | None = None
    executed_order_keys: list[str] = Field(default_factory=list)
    daily_snapshots: list[DailySnapshot] = Field(default_factory=list)
    trade_logs: list[TradeActionLog] = Field(default_factory=list)
    tuning_history: list[TuningRecord] = Field(default_factory=list)
    post_mortems: list[DailyPostMortem] = Field(default_factory=list)
    next_day_lessons: list[str] = Field(default_factory=list)
    symbol_cooldown_penalties: dict[str, float] = Field(default_factory=dict)


class ReportAccountOverview(BaseModel):
    account_label: str = "키움 모의투자 (KIWOOM_ENV=mock)"
    total_equity: float = 0.0
    cash: float = 0.0
    invested_value: float = 0.0
    unrealized_pnl: float = 0.0
    daily_return_pct: float = 0.0
    cumulative_return_pct: float = 0.0
    benchmark_cum_return_pct: float = 0.0
    alpha_pct: float = 0.0
    mdd_pct: float = 0.0
    positions: list[Position] = Field(default_factory=list)


class ReportStrategySummary(BaseModel):
    strategy: str
    strategy_label: str
    learning_window_days: int
    news_buy_threshold: float
    news_sell_threshold: float
    news_weight: float
    flow_weight: float
    global_weight: float
    price_weight: float
    stop_loss_atr_mult: float
    trailing_stop_atr_mult: float
    target_volatility_pct: float
    use_regime_filter: bool
    use_global_intel: bool
    use_investor_flow: bool


class SymbolEvaluationSummary(BaseModel):
    symbol: str
    name: str
    price: float
    action: str
    signal: int = 0
    composite_score: float = 0.0
    symbol_news_score: float = 0.0
    symbol_news_bias: str = "NEUTRAL"
    top_headline: str = ""
    flow_score: float | None = None
    global_score: float = 0.0
    price_score: float = 0.0
    flow_summary: str = ""
    detail: str = ""


class PublishedReportSnapshot(BaseModel):
    available: bool = True
    source: Literal["vercel_blob", "local_disk", "empty"] = "local_disk"
    experiment_id: str = "mock-30d"
    published_at: str = Field(default_factory=utc_now_iso)
    report_date: str
    day_number: int
    total_days: int = 30
    start_date: str
    end_date: str
    last_session_type: Literal["premarket", "trade", "review", "publish"] = "review"
    report_phase: Literal["premarket", "intraday_trade", "postmarket_review"] = (
        "postmarket_review"
    )
    premarket_plan: PreMarketStrategyPlan | None = None
    latest_post_mortem: DailyPostMortem | None = None
    post_mortem_history: list[DailyPostMortem] = Field(default_factory=list)
    account: ReportAccountOverview
    strategy: ReportStrategySummary
    global_intel: GlobalIntelSnapshot
    symbol_evaluations: list[SymbolEvaluationSummary] = Field(default_factory=list)
    today_actions: list[TradeActionLog] = Field(default_factory=list)
    recent_orders: list[TradeActionLog] = Field(default_factory=list)
    daily_snapshots: list[DailySnapshot] = Field(default_factory=list)
    tuning_history: list[TuningRecord] = Field(default_factory=list)
    available_dates: list[str] = Field(default_factory=list)
    report_markdown: str = ""
    arena: ArenaReportSummary | None = None


class ArenaArmDefinition(BaseModel):
    arm_id: str = Field(pattern=r"^[a-z0-9_-]+$")
    label: str
    description: str = ""
    initial_capital: float = Field(default=100_000_000.0, gt=0.0)
    is_primary: bool = False


class ArenaConfig(BaseModel):
    arena_id: str = "mock-30d"
    start_date: str
    end_date: str
    total_seed_capital: float = Field(default=500_000_000.0, gt=0.0)
    execution_mode: Literal["kiwoom_mock", "hybrid_local"] = "hybrid_local"
    symbols: list[str] = Field(default_factory=lambda: [code for code, _ in KOSPI8_SYMBOLS])
    arms: list[ArenaArmDefinition]


class ArenaState(BaseModel):
    initial_equity: float = 0.0
    peak_equity: float = 0.0
    benchmark_base_prices: dict[str, float] = Field(default_factory=dict)
    daily_snapshots: list[DailySnapshot] = Field(default_factory=list)


class ArenaArmReport(BaseModel):
    rank: int
    arm_id: str
    label: str
    description: str = ""
    strategy: str
    strategy_label: str
    initial_capital: float
    total_equity: float
    cash: float
    invested_value: float
    realized_pnl: float = 0.0
    unrealized_pnl: float = 0.0
    total_fees_paid: float = 0.0
    daily_return_pct: float = 0.0
    cumulative_return_pct: float = 0.0
    alpha_pct: float = 0.0
    mdd_pct: float = 0.0
    open_positions_count: int = 0
    trades_today: int = 0
    total_trades: int = 0
    post_mortem_grade: str = ""
    hit_rate_pct: float | None = None
    tuning_action: str = ""
    eod_flatten: bool = False
    auto_tune: bool = False
    params_summary: str = ""
    positions: list[Position] = Field(default_factory=list)
    today_actions: list[TradeActionLog] = Field(default_factory=list)
    daily_snapshots: list[DailySnapshot] = Field(default_factory=list)


class ArenaReportSummary(BaseModel):
    arena_id: str = "mock-30d"
    total_initial_capital: float = 500_000_000.0
    arm_count: int = 5
    total_equity: float = 0.0
    total_cash: float = 0.0
    total_invested_value: float = 0.0
    total_realized_pnl: float = 0.0
    total_unrealized_pnl: float = 0.0
    total_fees_paid: float = 0.0
    combined_daily_return_pct: float = 0.0
    combined_cumulative_return_pct: float = 0.0
    benchmark_cum_return_pct: float = 0.0
    combined_alpha_pct: float = 0.0
    combined_mdd_pct: float = 0.0
    leader_arm_id: str = ""
    leaderboard: list[ArenaArmReport] = Field(default_factory=list)


PublishedReportSnapshot.model_rebuild()
