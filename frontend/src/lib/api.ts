import type {
  AccountSummary,
  BacktestRequestPayload,
  BacktestResult,
  BotStartPayload,
  BotStatus,
  Candle,
  ExperimentReportResponse,
  GlobalIntelSnapshot,
  HealthResponse,
  OrderRecord,
  OrderRequestPayload,
  RiskStatus,
  StrategyCompareRequestPayload,
  StrategyCompareResult,
  SymbolInfo,
  WalkForwardRequestPayload,
  WalkForwardResult,
} from "@/lib/types";

const REQUEST_TIMEOUT_MS = 25_000;

export function resolveApiBaseUrl(): string {
  const configured = process.env.NEXT_PUBLIC_API_URL?.trim();
  if (configured) return configured.replace(/\/$/, "");
  if (typeof window !== "undefined") {
    const host = window.location.hostname;
    const port = window.location.port;
    if ((host === "localhost" || host === "127.0.0.1") && port === "3000") {
      return "http://localhost:8000";
    }
    return "";
  }
  return "http://localhost:8000";
}

export function resolveWsLiveUrl(): string {
  const token = process.env.NEXT_PUBLIC_API_TOKEN?.trim();
  const configured = process.env.NEXT_PUBLIC_WS_URL?.trim();
  let baseUrl: string;
  if (configured) {
    baseUrl = configured;
  } else if (typeof window !== "undefined") {
    const host = window.location.hostname;
    const port = window.location.port;
    if ((host === "localhost" || host === "127.0.0.1") && port === "3000") {
      baseUrl = "ws://localhost:8000/ws/live";
    } else {
      const wsProto = window.location.protocol === "https:" ? "wss:" : "ws:";
      baseUrl = `${wsProto}//${window.location.host}/ws/live`;
    }
  } else {
    baseUrl = "ws://localhost:8000/ws/live";
  }

  if (!token) return baseUrl;
  const separator = baseUrl.includes("?") ? "&" : "?";
  return `${baseUrl}${separator}token=${encodeURIComponent(token)}`;
}

interface FastApiErrorBody {
  detail?: string | Array<{ msg?: string }>;
}

function extractErrorMessage(body: FastApiErrorBody, fallback: string): string {
  if (typeof body.detail === "string" && body.detail.trim()) {
    return body.detail;
  }
  if (Array.isArray(body.detail) && body.detail.length > 0) {
    const joined = body.detail
      .map((item) => item?.msg)
      .filter((msg): msg is string => Boolean(msg))
      .join(", ");
    if (joined) return joined;
  }
  return fallback;
}

async function apiRequest<T>(path: string, init?: RequestInit): Promise<T> {
  const headers: Record<string, string> = {};
  if (init?.body !== undefined) {
    headers["Content-Type"] = "application/json";
  }
  const apiToken = process.env.NEXT_PUBLIC_API_TOKEN?.trim();
  if (apiToken) {
    headers["Authorization"] = `Bearer ${apiToken}`;
  }

  let signal = init?.signal;
  let timeoutId: ReturnType<typeof setTimeout> | undefined;
  let timeoutController: AbortController | undefined;

  if (!signal) {
    timeoutController = new AbortController();
    signal = timeoutController.signal;
    timeoutId = setTimeout(() => timeoutController?.abort(), REQUEST_TIMEOUT_MS);
  }

  try {
    const response = await fetch(`${resolveApiBaseUrl()}${path}`, {
      ...init,
      signal,
      headers: {
        ...headers,
        ...(init?.headers ?? {}),
      },
      cache: "no-store",
    });

    if (!response.ok) {
      let message = `HTTP ${response.status}`;
      try {
        const body = (await response.json()) as FastApiErrorBody;
        message = extractErrorMessage(body, message);
      } catch {
        // ignore non-JSON error body
      }
      throw new Error(message);
    }
    return (await response.json()) as T;
  } finally {
    if (timeoutId !== undefined) {
      clearTimeout(timeoutId);
    }
  }
}

export const tradingApi = {
  getHealth: (signal?: AbortSignal) =>
    apiRequest<HealthResponse>("/api/v1/health", { signal }),
  getSymbols: (signal?: AbortSignal) =>
    apiRequest<SymbolInfo[]>("/api/v1/symbols", { signal }),
  getAccount: (signal?: AbortSignal) =>
    apiRequest<AccountSummary>("/api/v1/account", { signal }),
  getChart: (symbol: string, days = 90, signal?: AbortSignal) =>
    apiRequest<Candle[]>(
      `/api/v1/chart/${encodeURIComponent(symbol)}?days=${days}`,
      { signal }
    ),
  getOrders: (signal?: AbortSignal) =>
    apiRequest<OrderRecord[]>("/api/v1/orders", { signal }),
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
  getRiskStatus: (signal?: AbortSignal) =>
    apiRequest<RiskStatus>("/api/v1/risk/status", { signal }),
  getMarketIntel: (signal?: AbortSignal) =>
    apiRequest<GlobalIntelSnapshot>("/api/v1/market-intel", { signal }),
  getExperimentReport: (reportDate?: string, signal?: AbortSignal) =>
    apiRequest<ExperimentReportResponse>(
      reportDate
        ? `/api/v1/experiment/report?report_date=${encodeURIComponent(reportDate)}`
        : "/api/v1/experiment/report",
      { signal }
    ),
  toggleKillSwitch: (active: boolean, reason: string) =>
    apiRequest<RiskStatus>("/api/v1/risk/kill-switch", {
      method: "POST",
      body: JSON.stringify({ active, reason }),
    }),
  getBotStatus: (signal?: AbortSignal) =>
    apiRequest<BotStatus>("/api/v1/bot/status", { signal }),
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
  runWalkForward: (payload: WalkForwardRequestPayload) =>
    apiRequest<WalkForwardResult>("/api/v1/backtest/walk-forward", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  compareStrategies: (payload: StrategyCompareRequestPayload) =>
    apiRequest<StrategyCompareResult>("/api/v1/backtest/compare", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
};
