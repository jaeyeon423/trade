import type {
  AccountSummary,
  BacktestRequestPayload,
  BacktestResult,
  BotStartPayload,
  BotStatus,
  Candle,
  HealthResponse,
  OrderRecord,
  OrderRequestPayload,
  RiskStatus,
  SymbolInfo,
} from "@/lib/types";

export const API_BASE_URL =
  process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

export const WS_LIVE_URL =
  process.env.NEXT_PUBLIC_WS_URL ?? "ws://localhost:8000/ws/live";

async function apiRequest<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API_BASE_URL}${path}`, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...(init?.headers ?? {}),
    },
    cache: "no-store",
  });
  if (!response.ok) {
    let message = `HTTP ${response.status}`;
    try {
      const body = (await response.json()) as { detail?: string };
      if (body.detail) message = body.detail;
    } catch {
      // ignore non-JSON error body
    }
    throw new Error(message);
  }
  return (await response.json()) as T;
}

export const tradingApi = {
  getHealth: () => apiRequest<HealthResponse>("/api/v1/health"),
  getSymbols: () => apiRequest<SymbolInfo[]>("/api/v1/symbols"),
  getAccount: () => apiRequest<AccountSummary>("/api/v1/account"),
  getChart: (symbol: string, days = 90) =>
    apiRequest<Candle[]>(`/api/v1/chart/${symbol}?days=${days}`),
  getOrders: () => apiRequest<OrderRecord[]>("/api/v1/orders"),
  placeOrder: (payload: OrderRequestPayload) =>
    apiRequest<OrderRecord>("/api/v1/orders", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  cancelOrder: (orderId: string, symbol = "", quantity = 0) =>
    apiRequest<OrderRecord>(
      `/api/v1/orders/${encodeURIComponent(orderId)}/cancel?symbol=${encodeURIComponent(symbol)}&quantity=${quantity}`,
      { method: "POST" }
    ),
  getRiskStatus: () => apiRequest<RiskStatus>("/api/v1/risk/status"),
  toggleKillSwitch: (active: boolean, reason: string) =>
    apiRequest<RiskStatus>("/api/v1/risk/kill-switch", {
      method: "POST",
      body: JSON.stringify({ active, reason }),
    }),
  getBotStatus: () => apiRequest<BotStatus>("/api/v1/bot/status"),
  startBot: (payload: BotStartPayload) =>
    apiRequest<BotStatus>("/api/v1/bot/start", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  stopBot: () => apiRequest<BotStatus>("/api/v1/bot/stop", { method: "POST" }),
  evaluateBotOnce: () =>
    apiRequest<BotStatus>("/api/v1/bot/evaluate-once", { method: "POST" }),
  runBacktest: (payload: BacktestRequestPayload) =>
    apiRequest<BacktestResult>("/api/v1/backtest", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
};
