"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { RefreshCw } from "lucide-react";

import { AccountOverview } from "@/components/AccountOverview";
import { BacktestPanel, type AppliedBotConfig } from "@/components/BacktestPanel";
import { DailyReportDashboard } from "@/components/DailyReportDashboard";
import { GlobalIntelCard } from "@/components/GlobalIntelCard";
import { OrderPanel } from "@/components/OrderPanel";
import { PriceChart } from "@/components/PriceChart";
import { StatusHeader } from "@/components/StatusHeader";
import { resolveWsLiveUrl, tradingApi } from "@/lib/api";
import type {
  AccountSummary,
  BacktestRequestPayload,
  BacktestResult,
  BotStatus,
  Candle,
  DashboardTab,
  ExperimentReportResponse,
  GlobalIntelSnapshot,
  HealthResponse,
  LiveSnapshotMessage,
  OrderRecord,
  OrderRequestPayload,
  RiskStatus,
  StrategyCompareRequestPayload,
  StrategyCompareResult,
  StrategyName,
  SymbolInfo,
  WalkForwardRequestPayload,
  WalkForwardResult,
} from "@/lib/types";

function isValidSnapshot(value: unknown): value is LiveSnapshotMessage {
  if (!value || typeof value !== "object") return false;
  const msg = value as Partial<LiveSnapshotMessage>;
  return (
    Array.isArray(msg.quotes) &&
    Boolean(msg.account && typeof msg.account === "object") &&
    Boolean(msg.bot && typeof msg.bot === "object") &&
    Boolean(msg.risk && typeof msg.risk === "object")
  );
}

function generateClientOrderId(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return `ui-${crypto.randomUUID()}`;
  }
  return `ui-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
}

export default function DashboardPage() {
  const [activeTab, setActiveTab] = useState<DashboardTab>("report");
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [symbols, setSymbols] = useState<SymbolInfo[]>([]);
  const [selectedSymbol, setSelectedSymbol] = useState("005930");
  const [account, setAccount] = useState<AccountSummary | null>(null);
  const [candles, setCandles] = useState<Candle[]>([]);
  const [orders, setOrders] = useState<OrderRecord[]>([]);
  const [bot, setBot] = useState<BotStatus | null>(null);
  const [risk, setRisk] = useState<RiskStatus | null>(null);
  const [wsConnected, setWsConnected] = useState(false);
  const [orderError, setOrderError] = useState<string | null>(null);
  const [backendError, setBackendError] = useState<string | null>(null);
  const [actionPending, setActionPending] = useState(false);
  const [backtestResult, setBacktestResult] = useState<BacktestResult | null>(null);
  const [walkForwardResult, setWalkForwardResult] = useState<WalkForwardResult | null>(null);
  const [compareResult, setCompareResult] = useState<StrategyCompareResult | null>(null);
  const [backtestLoading, setBacktestLoading] = useState(false);
  const [botStrategy, setBotStrategy] = useState<StrategyName>("news_catalyst");
  const [botRegimeFilter, setBotRegimeFilter] = useState(true);
  const [botStopLossAtr, setBotStopLossAtr] = useState(2.0);
  const [botTrailingAtr, setBotTrailingAtr] = useState(2.5);
  const [botTargetVol, setBotTargetVol] = useState(15);
  const [botGlobalIntel, setBotGlobalIntel] = useState(true);
  const [marketIntel, setMarketIntel] = useState<GlobalIntelSnapshot | null>(null);
  const [experimentReport, setExperimentReport] = useState<ExperimentReportResponse | null>(null);
  const [reportLoading, setReportLoading] = useState(true);
  const [selectedReportDate, setSelectedReportDate] = useState("");

  const selectedSymbolRef = useRef(selectedSymbol);
  selectedSymbolRef.current = selectedSymbol;
  const wsConnectedRef = useRef(wsConnected);
  wsConnectedRef.current = wsConnected;

  const loadAllRest = useCallback(async (symbolToLoad: string, signal?: AbortSignal) => {
    try {
      const [h, syms, acc, ch, ords, bt, rk, intelSnap] = await Promise.all([
        tradingApi.getHealth(signal),
        tradingApi.getSymbols(signal),
        tradingApi.getAccount(signal),
        tradingApi.getChart(symbolToLoad, 90, signal),
        tradingApi.getOrders(signal),
        tradingApi.getBotStatus(signal),
        tradingApi.getRiskStatus(signal),
        tradingApi.getMarketIntel(signal).catch(() => null),
      ]);
      if (signal?.aborted) return;
      setHealth(h);
      setSymbols(syms);
      setAccount(acc);
      setCandles(ch);
      setOrders(ords);
      setBot(bt);
      setRisk(rk);
      if (intelSnap) setMarketIntel(intelSnap);
      setBackendError(null);
    } catch (err) {
      if (err instanceof DOMException && err.name === "AbortError") return;
      setBackendError(
        err instanceof Error
          ? `백엔드 API 오류: ${err.message}`
          : "백엔드 API에 연결할 수 없습니다."
      );
    }
  }, []);

  const loadReport = useCallback(
    async (reportDate: string, signal?: AbortSignal) => {
      setReportLoading(true);
      try {
        const res = await tradingApi.getExperimentReport(reportDate || undefined, signal);
        if (signal?.aborted) return;
        setExperimentReport(res);
      } catch (err) {
        if (err instanceof DOMException && err.name === "AbortError") return;
      } finally {
        if (!signal?.aborted) setReportLoading(false);
      }
    },
    []
  );

  useEffect(() => {
    const controller = new AbortController();
    void loadReport(selectedReportDate, controller.signal);
    return () => controller.abort();
  }, [loadReport, selectedReportDate]);

  // Load REST state & chart when selectedSymbol changes (with AbortController)
  useEffect(() => {
    const controller = new AbortController();
    void loadAllRest(selectedSymbol, controller.signal);

    const chartInterval = setInterval(() => {
      if (wsConnectedRef.current) {
        void tradingApi
          .getChart(selectedSymbol, 90, controller.signal)
          .then((ch) => {
            if (!controller.signal.aborted) setCandles(ch);
          })
          .catch(() => undefined);
      } else {
        void loadAllRest(selectedSymbol, controller.signal);
      }
    }, 5000);

    return () => {
      controller.abort();
      clearInterval(chartInterval);
    };
  }, [loadAllRest, selectedSymbol]);

  // Persistent WebSocket live feed with reconnect & CONNECTING-safe cleanup
  useEffect(() => {
    let active = true;
    let ws: WebSocket | null = null;
    let reconnectTimer: ReturnType<typeof setTimeout> | undefined;
    let attempt = 0;

    const connect = () => {
      if (!active) return;
      try {
        ws = new WebSocket(resolveWsLiveUrl());
        ws.onopen = () => {
          if (!active) {
            ws?.close();
            return;
          }
          attempt = 0;
          setWsConnected(true);
        };
        ws.onclose = () => {
          if (!active) return;
          setWsConnected(false);
          const delay = Math.min(15_000, 1000 * 2 ** Math.min(attempt, 4));
          attempt += 1;
          reconnectTimer = setTimeout(connect, delay);
        };
        ws.onerror = () => {
          if (active) setWsConnected(false);
        };
        ws.onmessage = (event) => {
          if (!active) return;
          try {
            const parsed: unknown = JSON.parse(String(event.data));
            if (!isValidSnapshot(parsed)) return;
            setSymbols(parsed.quotes);
            setAccount(parsed.account);
            setBot(parsed.bot);
            setRisk(parsed.risk);
          } catch {
            // ignore malformed frames
          }
        };
      } catch {
        setWsConnected(false);
      }
    };

    connect();

    return () => {
      active = false;
      if (reconnectTimer !== undefined) {
        clearTimeout(reconnectTimer);
      }
      if (ws) {
        ws.onclose = null;
        ws.onerror = null;
        ws.onmessage = null;
        if (ws.readyState === WebSocket.OPEN) {
          ws.close();
        } else if (ws.readyState === WebSocket.CONNECTING) {
          ws.onopen = () => ws?.close();
        }
      }
    };
  }, []);

  const handleSubmitOrder = async (payload: OrderRequestPayload) => {
    setOrderError(null);
    try {
      await tradingApi.placeOrder({
        ...payload,
        client_order_id: payload.client_order_id ?? generateClientOrderId(),
      });
      await loadAllRest(selectedSymbolRef.current);
    } catch (err) {
      setOrderError(err instanceof Error ? err.message : "주문 처리 중 오류가 발생했습니다.");
    }
  };

  const handleCancelOrder = async (orderId: string, symbol: string, quantity: number) => {
    setOrderError(null);
    try {
      await tradingApi.cancelOrder(orderId, symbol, quantity);
      await loadAllRest(selectedSymbolRef.current);
    } catch (err) {
      setOrderError(err instanceof Error ? err.message : "주문 취소 실패");
    }
  };

  const handleToggleKillSwitch = async () => {
    if (actionPending) return;
    setActionPending(true);
    setBackendError(null);
    try {
      const nextActive = !(risk?.kill_switch_active ?? false);
      const updatedRisk = await tradingApi.toggleKillSwitch(
        nextActive,
        nextActive ? "대시보드 긴급 킬스위치 작동" : "수동 해제"
      );
      setRisk(updatedRisk);
      await loadAllRest(selectedSymbolRef.current);
    } catch (err) {
      setBackendError(
        err instanceof Error ? `킬스위치 제어 실패: ${err.message}` : "킬스위치 제어 실패"
      );
    } finally {
      setActionPending(false);
    }
  };

  const handleToggleBot = async () => {
    if (actionPending) return;
    setActionPending(true);
    setBackendError(null);
    try {
      if (bot?.running) {
        const stopped = await tradingApi.stopBot();
        setBot(stopped);
      } else {
        const started = await tradingApi.startBot({
          strategy: botStrategy,
          symbols: [
            "005930",
            "000660",
            "035420",
            "035720",
            "005380",
            "000270",
            "105560",
            "068270",
          ],
          order_qty: 2,
          interval_seconds: 5,
          short_window: 5,
          long_window: 20,
          rsi_period: 14,
          rsi_oversold: 30,
          rsi_overbought: 70,
          breakout_k: 0.5,
          use_noise_filter: true,
          momentum_window: 60,
          trend_ma_window: botStrategy === "news_catalyst" ? 20 : 60,
          use_regime_filter: botRegimeFilter,
          use_global_intel: botGlobalIntel,
          stop_loss_atr_mult: botStopLossAtr,
          trailing_stop_atr_mult: botTrailingAtr,
          target_volatility_pct: botTargetVol,
        });
        setBot(started);
      }
    } catch (err) {
      setBackendError(
        err instanceof Error ? `자동매매 제어 실패: ${err.message}` : "자동매매 제어 실패"
      );
    } finally {
      setActionPending(false);
    }
  };

  const handleEvaluateOnce = async () => {
    if (actionPending) return;
    setActionPending(true);
    setBackendError(null);
    try {
      const updated = await tradingApi.evaluateBotOnce();
      setBot(updated);
      await loadAllRest(selectedSymbolRef.current);
    } catch (err) {
      setBackendError(
        err instanceof Error ? `전략 평가 실패: ${err.message}` : "전략 평가 실패"
      );
    } finally {
      setActionPending(false);
    }
  };

  const handleRunBacktest = async (payload: BacktestRequestPayload) => {
    setBacktestLoading(true);
    try {
      const res = await tradingApi.runBacktest(payload);
      setBacktestResult(res);
      return res;
    } finally {
      setBacktestLoading(false);
    }
  };

  const handleRunWalkForward = async (payload: WalkForwardRequestPayload) => {
    setBacktestLoading(true);
    try {
      const res = await tradingApi.runWalkForward(payload);
      setWalkForwardResult(res);
      return res;
    } finally {
      setBacktestLoading(false);
    }
  };

  const handleCompareStrategies = async (payload: StrategyCompareRequestPayload) => {
    setBacktestLoading(true);
    try {
      const res = await tradingApi.compareStrategies(payload);
      setCompareResult(res);
      return res;
    } finally {
      setBacktestLoading(false);
    }
  };

  const handleApplyStrategyToBot = (cfg: AppliedBotConfig) => {
    setBotStrategy(cfg.strategy);
    setBotRegimeFilter(cfg.use_regime_filter);
    setBotStopLossAtr(cfg.stop_loss_atr_mult);
    setBotTrailingAtr(cfg.trailing_stop_atr_mult);
    setBotTargetVol(cfg.target_volatility_pct);
  };

  const selectedName =
    symbols.find((s) => s.symbol === selectedSymbol)?.name ?? selectedSymbol;

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100">
      <StatusHeader
        brokerMode={health?.broker_mode ?? "paper"}
        kiwoomEnv={health?.kiwoom_env ?? "mock"}
        wsConnected={wsConnected}
        killSwitchActive={risk?.kill_switch_active ?? false}
        botRunning={bot?.running ?? false}
        activeTab={activeTab}
        actionPending={actionPending}
        onSelectTab={setActiveTab}
        onToggleKillSwitch={() => void handleToggleKillSwitch()}
        onToggleBot={() => void handleToggleBot()}
      />

      <main className="mx-auto max-w-7xl space-y-5 px-4 py-5">
        {backendError && (
          <div
            role="alert"
            className="flex items-center justify-between rounded-xl border border-amber-500/40 bg-amber-500/10 px-4 py-2.5 text-xs text-amber-200"
          >
            <span>{backendError}</span>
            <button
              type="button"
              onClick={() => void loadAllRest(selectedSymbol)}
              className="inline-flex items-center gap-1 rounded bg-amber-500/20 px-2.5 py-1 font-semibold hover:bg-amber-500/30"
            >
              <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" /> 다시 연결
            </button>
          </div>
        )}

        {activeTab === "report" ? (
          <DailyReportDashboard
            report={experimentReport}
            loading={reportLoading}
            selectedDate={selectedReportDate}
            onSelectDate={setSelectedReportDate}
            onRefresh={() => void loadReport(selectedReportDate)}
          />
        ) : activeTab === "terminal" ? (
          <div className="grid grid-cols-1 gap-5 lg:grid-cols-12">
            <div className="space-y-5 lg:col-span-8">
              <GlobalIntelCard
                intel={marketIntel}
                onSelectSymbol={setSelectedSymbol}
              />
              <AccountOverview
                account={account}
                onSelectSymbol={setSelectedSymbol}
              />
              <PriceChart
                symbol={selectedSymbol}
                symbolName={selectedName}
                candles={candles}
              />

              <section className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
                <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <h2 className="text-sm font-semibold text-slate-100">
                      자동매매 엔진 로그 ({bot?.running ? "실행 중" : "대기 중"})
                    </h2>
                    <p className="text-xs text-slate-400">
                      1회 주문 한도{" "}
                      {risk ? `${risk.max_single_order_krw.toLocaleString("ko-KR")}원` : "-"} · 일일 손실 한도{" "}
                      {risk ? `${risk.max_daily_loss_pct}%` : "-"}
                    </p>
                  </div>

                  <div className="flex flex-wrap items-center gap-2">
                    <span className="rounded bg-emerald-500/15 px-2 py-1 text-[11px] font-medium text-emerald-300">
                      {botRegimeFilter ? "하락장 필터 ON" : "하락장 필터 OFF"} · ATR 손절{" "}
                      {botStopLossAtr}x / 트레일 {botTrailingAtr}x
                    </span>
                    <button
                      type="button"
                      onClick={() => setBotRegimeFilter((prev) => !prev)}
                      className="rounded border border-slate-700 bg-slate-950 px-2 py-1 text-[11px] text-slate-300 hover:bg-slate-800"
                    >
                      하락장 필터 {botRegimeFilter ? "끄기" : "켜기"}
                    </button>
                    <button
                      type="button"
                      onClick={() => setBotGlobalIntel((prev) => !prev)}
                      className="rounded border border-slate-700 bg-slate-950 px-2 py-1 text-[11px] text-slate-300 hover:bg-slate-800"
                    >
                      해외뉴스·수급 필터 {botGlobalIntel ? "끄기" : "켜기"}
                    </button>
                    <select
                      aria-label="자동매매 전략"
                      value={botStrategy}
                      onChange={(e) => setBotStrategy(e.target.value as StrategyName)}
                      className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1 text-xs text-slate-200"
                    >
                      <option value="news_catalyst">최신 뉴스·수급 주도형 (추천)</option>
                      <option value="volatility_breakout">변동성 돌파 (노이즈 필터)</option>
                      <option value="dual_momentum">듀얼 모멘텀 (추세 필터)</option>
                      <option value="sma_crossover">SMA 크로스오버</option>
                      <option value="rsi_mean_reversion">RSI 평균회귀</option>
                    </select>
                    <button
                      type="button"
                      disabled={actionPending}
                      onClick={() => void handleEvaluateOnce()}
                      className="rounded-lg border border-slate-700 bg-slate-800 px-3 py-1 text-xs font-medium text-slate-200 hover:bg-slate-700 disabled:opacity-40"
                    >
                      즉시 1회 평가
                    </button>
                  </div>
                </div>

                {!bot || bot.recent_events.length === 0 ? (
                  <p className="text-xs text-slate-500">
                    자동매매를 시작하거나 &ldquo;즉시 1회 평가&rdquo;를 클릭하면 전략 평가 이력이 기록됩니다.
                  </p>
                ) : (
                  <div className="max-h-48 space-y-1.5 overflow-y-auto text-xs">
                    {bot.recent_events.slice(0, 12).map((ev) => (
                      <div
                        key={`${ev.timestamp}-${ev.symbol}-${ev.action}-${ev.detail}`}
                        className="flex items-center justify-between rounded bg-slate-950/60 px-3 py-1.5"
                      >
                        <span className="font-medium text-slate-200">
                          [{ev.symbol}] {ev.action}
                        </span>
                        <span className="text-slate-400">{ev.detail}</span>
                      </div>
                    ))}
                  </div>
                )}
              </section>
            </div>

            <div className="lg:col-span-4">
              <OrderPanel
                symbols={symbols}
                selectedSymbol={selectedSymbol}
                onSelectSymbol={setSelectedSymbol}
                orders={orders}
                killSwitchActive={risk?.kill_switch_active ?? false}
                errorMessage={orderError}
                onSubmitOrder={handleSubmitOrder}
                onCancelOrder={handleCancelOrder}
              />
            </div>
          </div>
        ) : (
          <BacktestPanel
            key={selectedSymbol}
            symbols={symbols}
            defaultSymbol={selectedSymbol}
            result={backtestResult}
            walkForwardResult={walkForwardResult}
            compareResult={compareResult}
            loading={backtestLoading}
            onRunBacktest={handleRunBacktest}
            onRunWalkForward={handleRunWalkForward}
            onCompareStrategies={handleCompareStrategies}
            onApplyStrategy={handleApplyStrategyToBot}
          />
        )}
      </main>
    </div>
  );
}
