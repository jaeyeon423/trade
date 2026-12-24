export type OrderSide = "BUY" | "SELL";
export type OrderType = "LIMIT" | "MARKET";
export type OrderStatus = "OPEN" | "FILLED" | "CANCELLED" | "REJECTED";
export type StrategyName =
  | "news_catalyst"
  | "sma_crossover"
  | "rsi_mean_reversion"
  | "volatility_breakout"
  | "dual_momentum";

export interface QuoteTick {
  symbol: string;
  name: string;
  price: number;
  change: number;
  change_pct: number;
  volume: number;
  timestamp: string;
}

export interface SymbolInfo {
  symbol: string;
  name: string;
  market: string;
  quote: QuoteTick;
}

export interface Position {
  symbol: string;
  name: string;
  quantity: number;
  avg_price: number;
  current_price: number;
  market_value: number;
  unrealized_pnl: number;
  return_pct: number;
}

export interface AccountSummary {
  account_no: string;
  cash: number;
  total_equity: number;
  daily_start_equity: number;
  daily_pnl: number;
  daily_pnl_pct: number;
  unrealized_pnl: number;
  positions: Position[];
}

export interface Candle {
  date: string;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
  sma20: number | null;
  sma60: number | null;
  rsi14: number | null;
}

export interface OrderRequestPayload {
  symbol: string;
  side: OrderSide;
  order_type: OrderType;
  quantity: number;
  price?: number;
  client_order_id?: string;
}

export interface OrderRecord {
  order_id: string;
  client_order_id?: string | null;
  symbol: string;
  symbol_name: string;
  side: OrderSide;
  order_type: OrderType;
  quantity: number;
  requested_price?: number | null;
  filled_price: number;
  status: OrderStatus;
  message: string;
  created_at: string;
}

export interface RiskStatus {
  kill_switch_active: boolean;
  kill_switch_reason: string;
  max_single_order_krw: number;
  max_daily_loss_pct: number;
  max_position_weight_pct: number;
}

export interface BotEvaluationEvent {
  timestamp: string;
  symbol: string;
  strategy: string;
  signal: -1 | 0 | 1;
  action: string;
  detail: string;
}

export interface BotStatus {
  running: boolean;
  strategy: StrategyName;
  symbols: string[];
  order_qty: number;
  interval_seconds: number;
  use_regime_filter?: boolean;
  use_global_intel?: boolean;
  stop_loss_atr_mult?: number;
  trailing_stop_atr_mult?: number;
  target_volatility_pct?: number;
  last_evaluated_at: string | null;
  recent_events: BotEvaluationEvent[];
}

export interface BotStartPayload {
  strategy: StrategyName;
  symbols: string[];
  order_qty: number;
  interval_seconds: number;
  short_window: number;
  long_window: number;
  rsi_period: number;
  rsi_oversold: number;
  rsi_overbought: number;
  breakout_k?: number;
  use_noise_filter?: boolean;
  momentum_window?: number;
  trend_ma_window?: number;
  use_regime_filter?: boolean;
  use_global_intel?: boolean;
  stop_loss_atr_mult?: number;
  trailing_stop_atr_mult?: number;
  target_volatility_pct?: number;
}

export interface MacroIndicator {
  symbol: string;
  name: string;
  price: number;
  change_1d_pct: number;
  change_5d_pct: number;
}

export interface NewsHeadline {
  title: string;
  source: string;
  published_at: string;
  link: string;
  category:
    | "macro"
    | "korea_etf"
    | "semiconductor"
    | "korea_auto_bio"
    | "financial_bio"
    | "internet_tech";
  sentiment_score: number;
  matched_keywords: string[];
}

export interface SymbolNewsSummary {
  symbol: string;
  name: string;
  sentiment_score: number;
  headline_count: number;
  bias: "BULLISH" | "NEUTRAL" | "BEARISH";
  top_headline: string;
  top_source: string;
  catalysts: string[];
}

export interface GlobalIntelSnapshot {
  fetched_at: string;
  macro_indicators: MacroIndicator[];
  headlines: NewsHeadline[];
  macro_score: number;
  news_score: number;
  sector_scores: Record<string, number>;
  symbol_news?: Record<string, SymbolNewsSummary>;
  combined_score: number;
  regime: "RISK_OFF" | "CAUTION" | "NEUTRAL" | "RISK_ON";
  buy_size_multiplier: number;
  tighten_stops: boolean;
  risk_off_reasons: string[];
  degraded: boolean;
}

export interface BacktestRequestPayload {
  symbol: string;
  strategy: StrategyName;
  days: number;
  initial_capital: number;
  short_window: number;
  long_window: number;
  rsi_period: number;
  rsi_oversold: number;
  rsi_overbought: number;
  breakout_k?: number;
  use_noise_filter?: boolean;
  momentum_window?: number;
  trend_ma_window?: number;
  use_regime_filter?: boolean;
  stop_loss_atr_mult?: number;
  trailing_stop_atr_mult?: number;
  target_volatility_pct?: number;
  commission_rate: number;
  sell_tax_rate: number;
  slippage_bps: number;
}

export interface EquityPoint {
  date: string;
  equity: number;
  drawdown_pct: number;
  benchmark_equity?: number | null;
}

export interface BacktestTrade {
  entry_date: string;
  exit_date: string;
  entry_price: number;
  exit_price: number;
  quantity: number;
  pnl: number;
  return_pct: number;
  exit_reason?: string;
}

export interface BacktestResult {
  symbol: string;
  strategy: StrategyName;
  initial_capital: number;
  final_equity: number;
  total_return_pct: number;
  benchmark_return_pct?: number;
  excess_return_pct?: number;
  cagr_pct: number;
  max_drawdown_pct: number;
  sharpe_ratio: number;
  calmar_ratio?: number;
  profit_factor?: number;
  win_rate_pct: number;
  avg_win_pct?: number;
  avg_loss_pct?: number;
  expectancy_pct?: number;
  total_trades: number;
  stopped_out_trades?: number;
  equity_curve: EquityPoint[];
  trades: BacktestTrade[];
}

export interface WalkForwardRequestPayload extends BacktestRequestPayload {
  n_splits?: number;
}

export interface WalkForwardFold {
  fold: number;
  train_start: string;
  train_end: string;
  test_start: string;
  test_end: string;
  selected_params: Record<string, number | boolean>;
  in_sample_return_pct: number;
  in_sample_sharpe: number;
  out_of_sample_return_pct: number;
  out_of_sample_benchmark_pct: number;
  out_of_sample_sharpe: number;
  out_of_sample_mdd_pct: number;
  out_of_sample_trades: number;
}

export interface WalkForwardResult {
  symbol: string;
  strategy: StrategyName;
  n_splits: number;
  avg_in_sample_sharpe: number;
  avg_out_of_sample_sharpe: number;
  combined_oos_return_pct: number;
  combined_oos_benchmark_pct: number;
  combined_oos_excess_pct: number;
  worst_oos_mdd_pct: number;
  total_oos_trades: number;
  overfit_risk: "LOW" | "MODERATE" | "HIGH";
  verdict_summary: string;
  folds: WalkForwardFold[];
}

export interface StrategyCompareRequestPayload {
  symbol: string;
  days: number;
  initial_capital: number;
  use_regime_filter: boolean;
  stop_loss_atr_mult: number;
  trailing_stop_atr_mult: number;
  target_volatility_pct: number;
  commission_rate: number;
  sell_tax_rate: number;
  slippage_bps: number;
}

export interface StrategyCompareEntry {
  strategy: StrategyName;
  label: string;
  total_return_pct: number;
  benchmark_return_pct: number;
  excess_return_pct: number;
  cagr_pct: number;
  max_drawdown_pct: number;
  sharpe_ratio: number;
  calmar_ratio: number;
  profit_factor: number;
  win_rate_pct: number;
  expectancy_pct: number;
  total_trades: number;
  stopped_out_trades: number;
  score: number;
}

export interface StrategyCompareResult {
  symbol: string;
  days: number;
  benchmark_return_pct: number;
  recommended_strategy: StrategyName;
  entries: StrategyCompareEntry[];
}

export interface HealthResponse {
  status: string;
  broker_mode: string;
  kiwoom_env: string;
  kill_switch_active: boolean;
  bot_running: boolean;
}

export interface LiveSnapshotMessage {
  type: "snapshot" | "tick";
  quotes: SymbolInfo[];
  account: AccountSummary;
  bot: BotStatus;
  risk: RiskStatus;
}

export type DashboardTab = "report" | "terminal" | "backtest";

export interface ReportAccountOverview {
  account_label: string;
  total_equity: number;
  cash: number;
  invested_value: number;
  unrealized_pnl: number;
  daily_return_pct: number;
  cumulative_return_pct: number;
  benchmark_cum_return_pct: number;
  alpha_pct: number;
  mdd_pct: number;
  positions: Position[];
}

export interface ReportStrategySummary {
  strategy: string;
  strategy_label: string;
  learning_window_days: number;
  news_buy_threshold: number;
  news_sell_threshold: number;
  news_weight: number;
  flow_weight: number;
  global_weight: number;
  price_weight: number;
  stop_loss_atr_mult: number;
  trailing_stop_atr_mult: number;
  target_volatility_pct: number;
  use_regime_filter: boolean;
  use_global_intel: boolean;
  use_investor_flow: boolean;
}

export interface SymbolEvaluationSummary {
  symbol: string;
  name: string;
  price: number;
  action: string;
  signal: number;
  composite_score: number;
  symbol_news_score: number;
  symbol_news_bias: string;
  top_headline: string;
  flow_score?: number | null;
  global_score?: number;
  price_score?: number;
  flow_summary: string;
  detail: string;
}

export interface TradeActionLog {
  timestamp: string;
  date: string;
  symbol: string;
  symbol_name: string;
  action: string;
  quantity: number;
  price: number;
  order_id: string;
  detail: string;
}

export interface DailySnapshot {
  date: string;
  day_number: number;
  strategy: string;
  total_equity: number;
  cash: number;
  unrealized_pnl: number;
  daily_return_pct: number;
  cumulative_return_pct: number;
  benchmark_cum_return_pct: number;
  alpha_pct: number;
  mdd_pct: number;
  open_positions_count: number;
  trades_today: number;
}

export interface TuningRecord {
  date: string;
  action: "KEEP" | "TUNE_PARAMS" | "SWITCH_STRATEGY" | "DEFENSE_TIGHTEN";
  previous_strategy: string;
  new_strategy: string;
  changes: Record<string, { from: unknown; to: unknown }>;
  reason: string;
  evidence_oos_sharpe: number;
  evidence_overfit_risk: string;
}

export interface PreMarketStockPlan {
  symbol: string;
  name: string;
  current_price: number;
  category: "BUY_CANDIDATE" | "WATCH" | "AVOID_OR_SELL";
  composite_score: number;
  news_score: number;
  flow_score: number | null;
  global_score?: number;
  price_score?: number;
  atr_stop_price: number;
  rationale: string;
  top_headline: string;
}

export interface PreMarketStrategyPlan {
  date: string;
  generated_at: string;
  market_stance: "AGGRESSIVE" | "SELECTIVE_BUY" | "CAUTIOUS_WATCH" | "DEFENSIVE_HOLD";
  stance_label: string;
  headline_summary: string;
  key_macro_drivers: string[];
  buy_candidates: PreMarketStockPlan[];
  watch_list: PreMarketStockPlan[];
  avoid_or_sell_list: PreMarketStockPlan[];
  execution_rules: string[];
  carried_over_lessons?: string[];
  previous_review_grade?: string;
}

export interface StockPostMortem {
  symbol: string;
  name: string;
  planned_category: "BUY_CANDIDATE" | "WATCH" | "AVOID_OR_SELL";
  executed_action: string;
  planned_price: number;
  entry_price?: number | null;
  close_price: number;
  intraday_return_pct: number;
  trade_return_pct?: number | null;
  verdict: "HIT" | "PARTIAL" | "MISS_LOSS" | "MISS_OPPORTUNITY" | "NEUTRAL";
  verdict_label: string;
  expected_composite: number;
  news_score: number;
  flow_score?: number | null;
  global_score: number;
  price_score: number;
  mismatch_cause: string;
}

export interface FactorDiagnostic {
  factor: "news" | "flow" | "global" | "price";
  label: string;
  current_weight: number;
  next_weight: number;
  directional_hit_rate_pct: number;
  alignment_score: number;
  sample_count: number;
  diagnosis: string;
}

export interface DailyPostMortem {
  date: string;
  day_number: number;
  overall_grade: "A" | "B" | "C" | "D";
  verdict_summary: string;
  hit_rate_pct: number;
  buy_candidates_avg_return_pct?: number | null;
  avoid_list_avg_return_pct?: number | null;
  universe_avg_return_pct: number;
  selection_spread_pct?: number | null;
  executed_buys_avg_return_pct?: number | null;
  stock_reviews: StockPostMortem[];
  factor_diagnostics: FactorDiagnostic[];
  root_causes: string[];
  tomorrow_reflections: string[];
  parameter_updates: Record<string, { from: unknown; to: unknown }>;
}

export interface PublishedReportSnapshot {
  available: true;
  source: "vercel_blob" | "local_disk" | "empty";
  experiment_id: string;
  published_at: string;
  report_date: string;
  day_number: number;
  total_days: number;
  start_date: string;
  end_date: string;
  last_session_type: "premarket" | "trade" | "review" | "publish";
  report_phase?: "premarket" | "intraday_trade" | "postmarket_review";
  premarket_plan?: PreMarketStrategyPlan | null;
  latest_post_mortem?: DailyPostMortem | null;
  post_mortem_history?: DailyPostMortem[];
  account: ReportAccountOverview;
  strategy: ReportStrategySummary;
  global_intel: GlobalIntelSnapshot;
  symbol_evaluations: SymbolEvaluationSummary[];
  today_actions: TradeActionLog[];
  recent_orders: TradeActionLog[];
  daily_snapshots: DailySnapshot[];
  tuning_history: TuningRecord[];
  available_dates: string[];
  report_markdown: string;
  arena?: ArenaReportSummary | null;
}

export interface ArenaArmReport {
  rank: number;
  arm_id: string;
  label: string;
  description: string;
  strategy: string;
  strategy_label: string;
  initial_capital: number;
  total_equity: number;
  cash: number;
  invested_value: number;
  realized_pnl: number;
  unrealized_pnl: number;
  total_fees_paid: number;
  daily_return_pct: number;
  cumulative_return_pct: number;
  alpha_pct: number;
  mdd_pct: number;
  open_positions_count: number;
  trades_today: number;
  total_trades: number;
  post_mortem_grade: string;
  hit_rate_pct?: number | null;
  tuning_action: string;
  eod_flatten: boolean;
  auto_tune: boolean;
  params_summary: string;
  positions: Position[];
  today_actions: TradeActionLog[];
  daily_snapshots: DailySnapshot[];
}

export interface ArenaReportSummary {
  arena_id: string;
  total_initial_capital: number;
  arm_count: number;
  total_equity: number;
  total_cash: number;
  total_invested_value: number;
  total_realized_pnl: number;
  total_unrealized_pnl: number;
  total_fees_paid: number;
  combined_daily_return_pct: number;
  combined_cumulative_return_pct: number;
  benchmark_cum_return_pct: number;
  combined_alpha_pct: number;
  combined_mdd_pct: number;
  leader_arm_id: string;
  leaderboard: ArenaArmReport[];
}

export interface EmptyReportResponse {
  available: false;
  source: "empty";
  message: string;
}

export type ExperimentReportResponse = PublishedReportSnapshot | EmptyReportResponse;
