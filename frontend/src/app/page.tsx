"use client";

import { useCallback, useEffect, useState } from "react";
import { RefreshCw } from "lucide-react";

import { AccountOverview } from "@/components/AccountOverview";
import { BacktestPanel } from "@/components/BacktestPanel";
import { OrderPanel } from "@/components/OrderPanel";
import { PriceChart } from "@/components/PriceChart";
import { StatusHeader } from "@/components/StatusHeader";
import { WS_LIVE_URL, tradingApi } from "@/lib/api";
import type {
  AccountSummary,
  BacktestRequestPayload,
  BacktestResult,
  BotStatus,
  Candle,
  HealthResponse,
  LiveSnapshotMessage,
  OrderRecord,
  OrderRequestPayload,
  RiskStatus,
  StrategyName,
  SymbolInfo,
} from "@/lib/types";

export default function DashboardPage() {
  const [activeTab, setActiveTab] = useState<"terminal" | "backtest">("terminal");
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
  const [backtestResult, setBacktestResult] = useState<BacktestResult | null>(null);
  const [backtestLoading, setBacktestLoading] = useState(false);
  const [botStrategy, setBotStrategy] = useState<StrategyName>("sma_crossover");

  const loadAllRest = useCallback(async (symbolToLoad: string) => {
    try {
      const [h, syms, acc, ch, ords, bt, rk] = await Promise.all([
        tradingApi.getHealth(),
        tradingApi.getSymbols(),
        tradingApi.getAccount(),
        tradingApi.getChart(symbolToLoad, 90),
        tradingApi.getOrders(),
        tradingApi.getBotStatus(),
        tradingApi.getRiskStatus(),
      ]);
      setHealth(h);
      setSymbols(syms);
      setAccount(acc);
      setCandles(ch);
      setOrders(ords);
      setBot(bt);
      setRisk(rk);
      setBackendError(null);
    } catch (err) {
      setBackendError(
        err instanceof Error
          ? `백엔드 API 연결 대기 중: ${err.message}`
          : "백엔드 API에 연결할 수 없습니다."
      );
    }
  }, []);

  useEffect(() => {
    void loadAllRest(selectedSymbol);
  }, [loadAllRest, selectedSymbol]);

  useEffect(() => {
    let ws: WebSocket | null = null;
    let active = true;

    try {
      ws = new WebSocket(WS_LIVE_URL);
      ws.onopen = () => {
        if (active) setWsConnected(true);
      };
      ws.onclose = () => {
        if (active) setWsConnected(false);
      };
      ws.onerror = () => {
        if (active) setWsConnected(false);
      };
      ws.onmessage = (event) => {
        if (!active) return;
        try {
          const payload = JSON.parse(String(event.data)) as LiveSnapshotMessage;
          setSymbols(payload.quotes);
          setAccount(payload.account);
          setBot(payload.bot);
          setRisk(payload.risk);
        } catch {
          // ignore malformed frames
        }
      };
    } catch {
      setWsConnected(false);
    }

    const fallbackInterval = setInterval(() => {
      void tradingApi
        .getChart(selectedSymbol, 90)
        .then(setCandles)
        .catch(() => undefined);
    }, 5000);

    return () => {
      active = false;
      clearInterval(fallbackInterval);
      if (ws && ws.readyState === WebSocket.OPEN) {
        ws.close();
      }
    };
  }, [selectedSymbol]);

  const handleSubmitOrder = async (payload: OrderRequestPayload) => {
    setOrderError(null);
    try {
      await tradingApi.placeOrder(payload);
      await loadAllRest(selectedSymbol);
    } catch (err) {
      setOrderError(err instanceof Error ? err.message : "주문 처리 중 오류가 발생했습니다.");
    }
  };

  const handleCancelOrder = async (orderId: string, symbol: string, quantity: number) => {
    setOrderError(null);
    try {
      await tradingApi.cancelOrder(orderId, symbol, quantity);
      await loadAllRest(selectedSymbol);
    } catch (err) {
      setOrderError(err instanceof Error ? err.message : "주문 취소 실패");
    }
  };

  const handleToggleKillSwitch = async () => {
    const nextActive = !(risk?.kill_switch_active ?? false);
    const updatedRisk = await tradingApi.toggleKillSwitch(
      nextActive,
      nextActive ? "대시보드 긴급 킬스위치 작동" : "수동 해제"
    );
    setRisk(updatedRisk);
    await loadAllRest(selectedSymbol);
  };

  const handleToggleBot = async () => {
    if (bot?.running) {
      const stopped = await tradingApi.stopBot();
      setBot(stopped);
    } else {
      const started = await tradingApi.startBot({
        strategy: botStrategy,
        symbols: ["005930", "000660", "035420", "035720"],
        order_qty: 2,
        interval_seconds: 5,
        short_window: 5,
        long_window: 20,
        rsi_period: 14,
        rsi_oversold: 30,
        rsi_overbought: 70,
      });
      setBot(started);
    }
  };

  const handleEvaluateOnce = async () => {
    const updated = await tradingApi.evaluateBotOnce();
    setBot(updated);
    await loadAllRest(selectedSymbol);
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
        onSelectTab={setActiveTab}
        onToggleKillSwitch={() => void handleToggleKillSwitch()}
        onToggleBot={() => void handleToggleBot()}
      />

      <main className="mx-auto max-w-7xl space-y-5 px-4 py-5">
        {backendError && (
          <div className="flex items-center justify-between rounded-xl border border-amber-500/40 bg-amber-500/10 px-4 py-2.5 text-xs text-amber-200">
            <span>{backendError}</span>
            <button
              type="button"
              onClick={() => void loadAllRest(selectedSymbol)}
              className="inline-flex items-center gap-1 rounded bg-amber-500/20 px-2.5 py-1 font-semibold hover:bg-amber-500/30"
            >
              <RefreshCw className="h-3.5 w-3.5" /> 다시 연결
            </button>
          </div>
        )}

        {activeTab === "terminal" ? (
          <div className="grid grid-cols-1 gap-5 lg:grid-cols-12">
            <div className="space-y-5 lg:col-span-8">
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
                      1회 주문 한도 {risk ? `${risk.max_single_order_krw.toLocaleString("ko-KR")}원` : "-"} · 일일 손실 한도{" "}
                      {risk ? `${risk.max_daily_loss_pct}%` : "-"}
                    </p>
                  </div>

                  <div className="flex items-center gap-2">
                    <select
                      aria-label="자동매매 전략"
                      value={botStrategy}
                      onChange={(e) => setBotStrategy(e.target.value as StrategyName)}
                      className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1 text-xs text-slate-200"
                    >
                      <option value="sma_crossover">SMA 크로스오버</option>
                      <option value="rsi_mean_reversion">RSI 평균회귀</option>
                    </select>
                    <button
                      type="button"
                      onClick={() => void handleEvaluateOnce()}
                      className="rounded-lg border border-slate-700 bg-slate-800 px-3 py-1 text-xs font-medium text-slate-200 hover:bg-slate-700"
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
                    {bot.recent_events.slice(0, 12).map((ev, idx) => (
                      <div
                        key={`${ev.timestamp}-${ev.symbol}-${idx}`}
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
            symbols={symbols}
            defaultSymbol={selectedSymbol}
            result={backtestResult}
            loading={backtestLoading}
            onRunBacktest={handleRunBacktest}
          />
        )}
      </main>
    </div>
  );
}
