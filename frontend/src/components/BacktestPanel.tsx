"use client";

import { useState } from "react";
import { Play } from "lucide-react";

import { formatKRW, formatSignedKRW, formatSignedPct, krxColorClass } from "@/lib/format";
import type {
  BacktestRequestPayload,
  BacktestResult,
  StrategyName,
  SymbolInfo,
} from "@/lib/types";

interface BacktestPanelProps {
  symbols: SymbolInfo[];
  defaultSymbol: string;
  result: BacktestResult | null;
  loading: boolean;
  onRunBacktest: (payload: BacktestRequestPayload) => Promise<BacktestResult>;
}

export function BacktestPanel({
  symbols,
  defaultSymbol,
  result,
  loading,
  onRunBacktest,
}: BacktestPanelProps) {
  const [symbol, setSymbol] = useState(defaultSymbol);
  const [strategy, setStrategy] = useState<StrategyName>("sma_crossover");
  const [days, setDays] = useState("180");
  const [initialCapital, setInitialCapital] = useState("10000000");
  const [shortWindow, setShortWindow] = useState("5");
  const [longWindow, setLongWindow] = useState("20");
  const [rsiPeriod, setRsiPeriod] = useState("14");
  const [rsiOversold, setRsiOversold] = useState("30");
  const [rsiOverbought, setRsiOverbought] = useState("70");

  const handleRun = async (event: React.FormEvent) => {
    event.preventDefault();
    await onRunBacktest({
      symbol,
      strategy,
      days: Number(days) || 180,
      initial_capital: Number(initialCapital) || 10_000_000,
      short_window: Number(shortWindow) || 5,
      long_window: Number(longWindow) || 20,
      rsi_period: Number(rsiPeriod) || 14,
      rsi_oversold: Number(rsiOversold) || 30,
      rsi_overbought: Number(rsiOverbought) || 70,
      commission_rate: 0.00015,
      sell_tax_rate: 0.0015,
      slippage_bps: 5,
    });
  };

  const curvePoints = result?.equity_curve ?? [];
  const curveSvgPath = (() => {
    if (curvePoints.length < 2) return "";
    const w = 700;
    const h = 180;
    const minEq = Math.min(...curvePoints.map((p) => p.equity));
    const maxEq = Math.max(...curvePoints.map((p) => p.equity));
    const span = Math.max(maxEq - minEq, 1);
    return curvePoints
      .map((pt, idx) => {
        const x = (idx / (curvePoints.length - 1)) * w;
        const y = h - 12 - ((pt.equity - minEq) / span) * (h - 24);
        return `${idx === 0 ? "M" : "L"} ${x.toFixed(1)} ${y.toFixed(1)}`;
      })
      .join(" ");
  })();

  return (
    <section className="space-y-4">
      <form
        onSubmit={handleRun}
        className="rounded-xl border border-slate-800 bg-slate-900/70 p-4"
      >
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="text-sm font-semibold text-slate-100">
              KRX 수수료·세금 반영 백테스팅 시뮬레이터
            </h2>
            <p className="text-xs text-slate-400">
              매수/매도 수수료 0.015%, 매도 거래세 0.15%, 슬리피지 5bps, t+1 시가 체결 (Lookahead-Free)
            </p>
          </div>
          <button
            type="submit"
            disabled={loading}
            className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-600 px-4 py-2 text-xs font-bold text-white transition hover:bg-emerald-500 disabled:opacity-40"
          >
            <Play className="h-3.5 w-3.5" />
            {loading ? "시뮬레이션 중..." : "백테스트 실행"}
          </button>
        </div>

        <div className="grid grid-cols-2 gap-3 md:grid-cols-5">
          <div>
            <label htmlFor="bt-symbol" className="block text-[11px] text-slate-400">
              대상 종목
            </label>
            <select
              id="bt-symbol"
              value={symbol}
              onChange={(e) => setSymbol(e.target.value)}
              className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-100"
            >
              {symbols.map((s) => (
                <option key={s.symbol} value={s.symbol}>
                  {s.name} ({s.symbol})
                </option>
              ))}
            </select>
          </div>

          <div>
            <label htmlFor="bt-strategy" className="block text-[11px] text-slate-400">
              전략 선택
            </label>
            <select
              id="bt-strategy"
              value={strategy}
              onChange={(e) => setStrategy(e.target.value as StrategyName)}
              className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-100"
            >
              <option value="sma_crossover">SMA 골든/데드 크로스</option>
              <option value="rsi_mean_reversion">RSI 평균회귀</option>
            </select>
          </div>

          <div>
            <label htmlFor="bt-days" className="block text-[11px] text-slate-400">
              기간 (거래일)
            </label>
            <input
              id="bt-days"
              type="number"
              min="30"
              max="500"
              value={days}
              onChange={(e) => setDays(e.target.value)}
              className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-100"
            />
          </div>

          <div>
            <label htmlFor="bt-capital" className="block text-[11px] text-slate-400">
              초기 투자금 (원)
            </label>
            <input
              id="bt-capital"
              type="number"
              min="100000"
              step="100000"
              value={initialCapital}
              onChange={(e) => setInitialCapital(e.target.value)}
              className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-100"
            />
          </div>

          {strategy === "sma_crossover" ? (
            <div className="grid grid-cols-2 gap-1.5">
              <div>
                <label htmlFor="bt-short" className="block text-[11px] text-slate-400">
                  단기 SMA
                </label>
                <input
                  id="bt-short"
                  type="number"
                  value={shortWindow}
                  onChange={(e) => setShortWindow(e.target.value)}
                  className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-2 py-1.5 text-xs text-slate-100"
                />
              </div>
              <div>
                <label htmlFor="bt-long" className="block text-[11px] text-slate-400">
                  장기 SMA
                </label>
                <input
                  id="bt-long"
                  type="number"
                  value={longWindow}
                  onChange={(e) => setLongWindow(e.target.value)}
                  className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-2 py-1.5 text-xs text-slate-100"
                />
              </div>
            </div>
          ) : (
            <div className="grid grid-cols-3 gap-1">
              <div>
                <label htmlFor="bt-rsi-p" className="block text-[11px] text-slate-400">
                  기간
                </label>
                <input
                  id="bt-rsi-p"
                  type="number"
                  value={rsiPeriod}
                  onChange={(e) => setRsiPeriod(e.target.value)}
                  className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-1.5 py-1.5 text-xs text-slate-100"
                />
              </div>
              <div>
                <label htmlFor="bt-rsi-os" className="block text-[11px] text-slate-400">
                  과매도
                </label>
                <input
                  id="bt-rsi-os"
                  type="number"
                  value={rsiOversold}
                  onChange={(e) => setRsiOversold(e.target.value)}
                  className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-1.5 py-1.5 text-xs text-slate-100"
                />
              </div>
              <div>
                <label htmlFor="bt-rsi-ob" className="block text-[11px] text-slate-400">
                  과매수
                </label>
                <input
                  id="bt-rsi-ob"
                  type="number"
                  value={rsiOverbought}
                  onChange={(e) => setRsiOverbought(e.target.value)}
                  className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-1.5 py-1.5 text-xs text-slate-100"
                />
              </div>
            </div>
          )}
        </div>
      </form>

      {result && (
        <>
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
            <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
              <p className="text-xs text-slate-400">총 수익률</p>
              <p className={`mt-1 text-lg font-bold ${krxColorClass(result.total_return_pct)}`}>
                {formatSignedPct(result.total_return_pct)}
              </p>
              <p className="text-[11px] text-slate-500">
                최종 자산 {formatKRW(result.final_equity)}
              </p>
            </div>
            <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
              <p className="text-xs text-slate-400">최대 낙폭 (MDD)</p>
              <p className="mt-1 text-lg font-bold text-blue-400">
                -{result.max_drawdown_pct.toFixed(2)}%
              </p>
              <p className="text-[11px] text-slate-500">
                연환산 CAGR {formatSignedPct(result.cagr_pct)}
              </p>
            </div>
            <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
              <p className="text-xs text-slate-400">샤프 지수</p>
              <p className="mt-1 text-lg font-bold text-slate-100">
                {result.sharpe_ratio.toFixed(2)}
              </p>
              <p className="text-[11px] text-slate-500">연율화 무위험 0% 기준</p>
            </div>
            <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
              <p className="text-xs text-slate-400">승률</p>
              <p className="mt-1 text-lg font-bold text-emerald-400">
                {result.win_rate_pct.toFixed(1)}%
              </p>
              <p className="text-[11px] text-slate-500">총 {result.total_trades}회 매매</p>
            </div>
          </div>

          <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
            <h3 className="mb-2 text-sm font-semibold text-slate-200">자산 곡선 (Equity Curve)</h3>
            <svg viewBox="0 0 700 180" className="w-full">
              {curveSvgPath && (
                <path
                  d={curveSvgPath}
                  fill="none"
                  stroke="#10b981"
                  strokeWidth="2"
                />
              )}
            </svg>
          </div>

          <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
            <h3 className="mb-2 text-sm font-semibold text-slate-200">시뮬레이션 체결 내역</h3>
            {result.trades.length === 0 ? (
              <p className="text-xs text-slate-500">조건을 충족한 매매 신호가 없습니다.</p>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs">
                  <thead className="border-b border-slate-800 text-slate-400">
                    <tr>
                      <th className="py-2 pr-3">진입일</th>
                      <th className="py-2 pr-3">청산일</th>
                      <th className="py-2 pr-3 text-right">진입가</th>
                      <th className="py-2 pr-3 text-right">청산가</th>
                      <th className="py-2 pr-3 text-right">수량</th>
                      <th className="py-2 text-right">손익 (수익률)</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-800/70">
                    {result.trades.map((trade, idx) => (
                      <tr key={`${trade.entry_date}-${idx}`}>
                        <td className="py-2 pr-3 text-slate-200">{trade.entry_date}</td>
                        <td className="py-2 pr-3 text-slate-200">{trade.exit_date}</td>
                        <td className="py-2 pr-3 text-right text-slate-300">
                          {formatKRW(trade.entry_price)}
                        </td>
                        <td className="py-2 pr-3 text-right text-slate-300">
                          {formatKRW(trade.exit_price)}
                        </td>
                        <td className="py-2 pr-3 text-right text-slate-300">
                          {trade.quantity.toLocaleString("ko-KR")}주
                        </td>
                        <td className={`py-2 text-right font-semibold ${krxColorClass(trade.pnl)}`}>
                          {formatSignedKRW(trade.pnl)} ({formatSignedPct(trade.return_pct)})
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        </>
      )}
    </section>
  );
}
