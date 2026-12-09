export type OrderSide = "BUY" | "SELL";
export type OrderType = "LIMIT" | "MARKET";
export type OrderStatus = "OPEN" | "FILLED" | "CANCELLED" | "REJECTED";
export type StrategyName = "sma_crossover" | "rsi_mean_reversion";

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
  commission_rate: number;
  sell_tax_rate: number;
  slippage_bps: number;
}

export interface EquityPoint {
  date: string;
  equity: number;
  drawdown_pct: number;
}

export interface BacktestTrade {
  entry_date: string;
  exit_date: string;
  entry_price: number;
  exit_price: number;
  quantity: number;
  pnl: number;
  return_pct: number;
}

export interface BacktestResult {
  symbol: string;
  strategy: StrategyName;
  initial_capital: number;
  final_equity: number;
  total_return_pct: number;
  cagr_pct: number;
  max_drawdown_pct: number;
  sharpe_ratio: number;
  win_rate_pct: number;
  total_trades: number;
  equity_curve: EquityPoint[];
  trades: BacktestTrade[];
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
