"use client";

import { useState } from "react";
import { AlertTriangle, BarChart3, CheckCircle2, Play, ShieldCheck } from "lucide-react";

import { formatKRW, formatSignedKRW, formatSignedPct, krxColorClass } from "@/lib/format";
import type {
  BacktestRequestPayload,
  BacktestResult,
  StrategyCompareRequestPayload,
  StrategyCompareResult,
  StrategyName,
  SymbolInfo,
  WalkForwardRequestPayload,
  WalkForwardResult,
} from "@/lib/types";

export interface AppliedBotConfig {
  strategy: StrategyName;
  use_regime_filter: boolean;
  stop_loss_atr_mult: number;
  trailing_stop_atr_mult: number;
  target_volatility_pct: number;
}

interface BacktestPanelProps {
  symbols: SymbolInfo[];
  defaultSymbol: string;
  result: BacktestResult | null;
  walkForwardResult?: WalkForwardResult | null;
  compareResult?: StrategyCompareResult | null;
  loading: boolean;
  onRunBacktest: (payload: BacktestRequestPayload) => Promise<BacktestResult>;
  onRunWalkForward?: (payload: WalkForwardRequestPayload) => Promise<WalkForwardResult>;
  onCompareStrategies?: (
    payload: StrategyCompareRequestPayload
  ) => Promise<StrategyCompareResult>;
  onApplyStrategy?: (config: AppliedBotConfig) => void;
}

const EXIT_REASON_LABELS: Record<string, { label: string; cls: string }> = {
  SIGNAL: { label: "신호", cls: "bg-slate-800 text-slate-300" },
  STOP_LOSS: { label: "ATR 손절", cls: "bg-red-500/20 text-red-300" },
  TRAILING_STOP: { label: "트레일링", cls: "bg-amber-500/20 text-amber-300" },
  END_OF_PERIOD: { label: "기말청산", cls: "bg-slate-800 text-slate-400" },
};

const OVERFIT_BADGE: Record<"LOW" | "MODERATE" | "HIGH", { label: string; cls: string }> = {
  LOW: { label: "과최적화 위험 낮음 (LOW)", cls: "bg-emerald-500/20 text-emerald-300 border-emerald-500/40" },
  MODERATE: { label: "주의 필요 (MODERATE)", cls: "bg-amber-500/20 text-amber-200 border-amber-500/40" },
  HIGH: { label: "과최적화 위험 높음 (HIGH)", cls: "bg-red-500/20 text-red-300 border-red-500/40" },
};

export function BacktestPanel({
  symbols,
  defaultSymbol,
  result,
  walkForwardResult,
  compareResult,
  loading,
  onRunBacktest,
  onRunWalkForward,
  onCompareStrategies,
  onApplyStrategy,
}: BacktestPanelProps) {
  const [symbol, setSymbol] = useState(defaultSymbol);
  const [strategy, setStrategy] = useState<StrategyName>("volatility_breakout");
  const [days, setDays] = useState("120");
  const [initialCapital, setInitialCapital] = useState("10000000");
  const [shortWindow, setShortWindow] = useState("5");
  const [longWindow, setLongWindow] = useState("20");
  const [rsiPeriod, setRsiPeriod] = useState("14");
  const [rsiOversold, setRsiOversold] = useState("30");
  const [rsiOverbought, setRsiOverbought] = useState("70");
  const [breakoutK, setBreakoutK] = useState("0.5");
  const [useNoiseFilter, setUseNoiseFilter] = useState(true);
  const [momentumWindow, setMomentumWindow] = useState("60");
  const [trendMaWindow, setTrendMaWindow] = useState("60");
  const [useRegimeFilter, setUseRegimeFilter] = useState(true);
  const [stopLossAtr, setStopLossAtr] = useState("2.0");
  const [trailingStopAtr, setTrailingStopAtr] = useState("2.5");
  const [targetVolPct, setTargetVolPct] = useState("15");
  const [appliedNotice, setAppliedNotice] = useState<string | null>(null);
  const [formError, setFormError] = useState<string | null>(null);

  const buildValidatedPayload = (): BacktestRequestPayload | null => {
    const parsedDays = Number(days);
    const parsedCapital = Number(initialCapital);
    const parsedShort = Number(shortWindow);
    const parsedLong = Number(longWindow);
    const parsedRsiPeriod = Number(rsiPeriod);
    const parsedOversold = Number(rsiOversold);
    const parsedOverbought = Number(rsiOverbought);
    const parsedBreakoutK = Number(breakoutK);
    const parsedMomentum = Number(momentumWindow);
    const parsedTrendMa = Number(trendMaWindow);
    const parsedStopAtr = Number(stopLossAtr);
    const parsedTrailAtr = Number(trailingStopAtr);
    const parsedTargetVol = Number(targetVolPct);

    if (!Number.isInteger(parsedDays) || parsedDays < 30 || parsedDays > 500) {
      setFormError("백테스트 기간은 30~500 거래일 사이여야 합니다.");
      return null;
    }
    if (!Number.isFinite(parsedCapital) || parsedCapital < 100_000) {
      setFormError("초기 투자금은 100,000원 이상이어야 합니다.");
      return null;
    }
    if (
      (strategy === "sma_crossover" || strategy === "dual_momentum") &&
      parsedShort >= parsedLong
    ) {
      setFormError("단기 기간은 장기 기간보다 작아야 합니다.");
      return null;
    }
    if (strategy === "rsi_mean_reversion" && parsedOversold >= parsedOverbought) {
      setFormError("RSI 과매도 기준선은 과매수 기준선보다 작아야 합니다.");
      return null;
    }
    if (!Number.isFinite(parsedBreakoutK) || parsedBreakoutK < 0.1 || parsedBreakoutK > 1.5) {
      setFormError("돌파 K 계수는 0.1~1.5 사이여야 합니다.");
      return null;
    }

    return {
      symbol,
      strategy,
      days: parsedDays,
      initial_capital: parsedCapital,
      short_window: parsedShort,
      long_window: parsedLong,
      rsi_period: parsedRsiPeriod,
      rsi_oversold: parsedOversold,
      rsi_overbought: parsedOverbought,
      breakout_k: parsedBreakoutK,
      use_noise_filter: useNoiseFilter,
      momentum_window: parsedMomentum,
      trend_ma_window: parsedTrendMa,
      use_regime_filter: useRegimeFilter,
      stop_loss_atr_mult: parsedStopAtr,
      trailing_stop_atr_mult: parsedTrailAtr,
      target_volatility_pct: parsedTargetVol,
      commission_rate: 0.00015,
      sell_tax_rate: 0.0015,
      slippage_bps: 5,
    };
  };

  const handleRun = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setFormError(null);
    const payload = buildValidatedPayload();
    if (!payload) return;
    try {
      await onRunBacktest(payload);
    } catch (err) {
      setFormError(
        err instanceof Error ? err.message : "백테스트 실행 중 오류가 발생했습니다."
      );
    }
  };

  const handleWalkForward = async () => {
    if (!onRunWalkForward) return;
    setFormError(null);
    const payload = buildValidatedPayload();
    if (!payload) return;
    if (payload.days < 90) {
      setFormError("Walk-Forward 검증은 최소 90 거래일 이상이 필요합니다.");
      return;
    }
    try {
      await onRunWalkForward({ ...payload, n_splits: 3 });
    } catch (err) {
      setFormError(
        err instanceof Error ? err.message : "Walk-Forward 검증 중 오류가 발생했습니다."
      );
    }
  };

  const handleCompare = async () => {
    if (!onCompareStrategies) return;
    setFormError(null);
    const payload = buildValidatedPayload();
    if (!payload) return;
    const compareDays = Math.max(60, payload.days);
    try {
      await onCompareStrategies({
        symbol: payload.symbol,
        days: compareDays,
        initial_capital: payload.initial_capital,
        use_regime_filter: Boolean(payload.use_regime_filter),
        stop_loss_atr_mult: payload.stop_loss_atr_mult ?? 2.0,
        trailing_stop_atr_mult: payload.trailing_stop_atr_mult ?? 2.5,
        target_volatility_pct: payload.target_volatility_pct ?? 15,
        commission_rate: payload.commission_rate,
        sell_tax_rate: payload.sell_tax_rate,
        slippage_bps: payload.slippage_bps,
      });
    } catch (err) {
      setFormError(
        err instanceof Error ? err.message : "전략 비교 실행 중 오류가 발생했습니다."
      );
    }
  };

  const handleApplyToBot = (selectedStrategy: StrategyName) => {
    const config: AppliedBotConfig = {
      strategy: selectedStrategy,
      use_regime_filter: useRegimeFilter,
      stop_loss_atr_mult: Number(stopLossAtr) || 0,
      trailing_stop_atr_mult: Number(trailingStopAtr) || 0,
      target_volatility_pct: Number(targetVolPct) || 0,
    };
    setStrategy(selectedStrategy);
    onApplyStrategy?.(config);
    setAppliedNotice(`'${selectedStrategy}' 전략과 방어 설정을 실시간 봇에 적용했습니다.`);
  };

  const curvePoints = result?.equity_curve ?? [];
  const hasBenchmark = curvePoints.some(
    (p) => typeof p.benchmark_equity === "number" && Number.isFinite(p.benchmark_equity)
  );
  const { strategyPath, benchmarkPath } = (() => {
    if (curvePoints.length < 2) return { strategyPath: "", benchmarkPath: "" };
    const w = 700;
    const h = 180;
    const values = curvePoints.flatMap((p) =>
      typeof p.benchmark_equity === "number" ? [p.equity, p.benchmark_equity] : [p.equity]
    );
    const minEq = Math.min(...values);
    const maxEq = Math.max(...values);
    const span = Math.max(maxEq - minEq, 1);

    const toPath = (extractor: (pt: (typeof curvePoints)[number]) => number) =>
      curvePoints
        .map((pt, idx) => {
          const x = (idx / (curvePoints.length - 1)) * w;
          const y = h - 12 - ((extractor(pt) - minEq) / span) * (h - 24);
          return `${idx === 0 ? "M" : "L"} ${x.toFixed(1)} ${y.toFixed(1)}`;
        })
        .join(" ");

    return {
      strategyPath: toPath((p) => p.equity),
      benchmarkPath: hasBenchmark
        ? toPath((p) => p.benchmark_equity ?? p.equity)
        : "",
    };
  })();

  const excessReturn = result?.excess_return_pct ?? 0;
  const benchmarkReturn = result?.benchmark_return_pct ?? 0;
  const calmarRatio = result?.calmar_ratio ?? 0;
  const profitFactor = result?.profit_factor ?? 0;
  const expectancyPct = result?.expectancy_pct ?? 0;
  const stoppedTrades = result?.stopped_out_trades ?? 0;

  return (
    <section className="space-y-4">
      <form
        onSubmit={handleRun}
        className="rounded-xl border border-slate-800 bg-slate-900/70 p-4"
      >
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="text-sm font-semibold text-slate-100">
              KRX 수수료·세금·리스크 방어 백테스팅 연구실
            </h2>
            <p className="text-xs text-slate-400">
              매수/매도 수수료 0.015%, 매도 거래세 0.15%, 슬리피지 5bps, t+1 시가 체결 (Lookahead-Free)
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {onCompareStrategies && (
              <button
                type="button"
                disabled={loading}
                onClick={() => void handleCompare()}
                className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-800 px-3 py-2 text-xs font-semibold text-slate-200 transition hover:bg-slate-700 disabled:opacity-40"
              >
                <BarChart3 className="h-3.5 w-3.5" aria-hidden="true" />
                4개 전략 비교
              </button>
            )}
            {onRunWalkForward && (
              <button
                type="button"
                disabled={loading}
                onClick={() => void handleWalkForward()}
                className="inline-flex items-center gap-1.5 rounded-lg border border-indigo-500/40 bg-indigo-500/15 px-3 py-2 text-xs font-semibold text-indigo-200 transition hover:bg-indigo-500/25 disabled:opacity-40"
              >
                <ShieldCheck className="h-3.5 w-3.5" aria-hidden="true" />
                Walk-Forward 검증
              </button>
            )}
            <button
              type="submit"
              disabled={loading}
              className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-600 px-4 py-2 text-xs font-bold text-white transition hover:bg-emerald-500 disabled:opacity-40"
            >
              <Play className="h-3.5 w-3.5" aria-hidden="true" />
              {loading ? "시뮬레이션 중..." : "백테스트 실행"}
            </button>
          </div>
        </div>

        {formError && (
          <div
            role="alert"
            className="mb-3 flex items-start gap-2 rounded-lg border border-red-500/40 bg-red-500/10 p-2.5 text-xs text-red-300"
          >
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
            <span>{formError}</span>
          </div>
        )}

        {appliedNotice && (
          <div className="mb-3 flex items-center gap-2 rounded-lg border border-emerald-500/40 bg-emerald-500/10 p-2.5 text-xs text-emerald-200">
            <CheckCircle2 className="h-4 w-4 shrink-0" aria-hidden="true" />
            <span>{appliedNotice}</span>
          </div>
        )}

        <div className="grid grid-cols-2 gap-3 md:grid-cols-5">
          <div>
            <label htmlFor="bt-symbol" className="block text-[11px] text-slate-400">
              대상 종목
            </label>
            <select
              id="bt-symbol"
              name="symbol"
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
              name="strategy"
              value={strategy}
              onChange={(e) => setStrategy(e.target.value as StrategyName)}
              className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-100"
            >
              <option value="news_catalyst">최신 뉴스·수급 주도형 (단기 20일 베이스라인)</option>
              <option value="volatility_breakout">변동성 돌파 + 노이즈 필터 (추천)</option>
              <option value="dual_momentum">듀얼 모멘텀 + 추세 필터 (방어형)</option>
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
              name="days"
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
              name="initial_capital"
              type="number"
              min="100000"
              step="100000"
              value={initialCapital}
              onChange={(e) => setInitialCapital(e.target.value)}
              className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-100"
            />
          </div>

          {strategy === "news_catalyst" ? (
            <div className="flex items-center rounded-lg border border-indigo-500/30 bg-indigo-500/10 px-2.5 py-1.5 text-[11px] leading-snug text-indigo-200">
              실전은 최신 뉴스·수급 85% + 단기 20일 추세 15% (백테스트는 단기 추세 베이스라인만 시뮬레이션)
            </div>
          ) : strategy === "volatility_breakout" ? (
            <div className="grid grid-cols-2 gap-1.5">
              <div>
                <label htmlFor="bt-k" className="block text-[11px] text-slate-400">
                  돌파 K 계수
                </label>
                <input
                  id="bt-k"
                  name="breakout_k"
                  type="number"
                  min="0.1"
                  max="1.5"
                  step="0.05"
                  value={breakoutK}
                  onChange={(e) => setBreakoutK(e.target.value)}
                  className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-2 py-1.5 text-xs text-slate-100"
                />
              </div>
              <div className="flex items-end pb-1.5">
                <label className="inline-flex cursor-pointer items-center gap-1.5 text-[11px] text-slate-300">
                  <input
                    type="checkbox"
                    checked={useNoiseFilter}
                    onChange={(e) => setUseNoiseFilter(e.target.checked)}
                    className="rounded border-slate-700 bg-slate-950 text-emerald-500"
                  />
                  노이즈 적응
                </label>
              </div>
            </div>
          ) : strategy === "dual_momentum" ? (
            <div className="grid grid-cols-2 gap-1.5">
              <div>
                <label htmlFor="bt-mom-w" className="block text-[11px] text-slate-400">
                  모멘텀 기간
                </label>
                <input
                  id="bt-mom-w"
                  name="momentum_window"
                  type="number"
                  min="10"
                  max="250"
                  value={momentumWindow}
                  onChange={(e) => setMomentumWindow(e.target.value)}
                  className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-2 py-1.5 text-xs text-slate-100"
                />
              </div>
              <div>
                <label htmlFor="bt-trend-ma" className="block text-[11px] text-slate-400">
                  추세선 MA
                </label>
                <input
                  id="bt-trend-ma"
                  name="trend_ma_window"
                  type="number"
                  min="5"
                  max="250"
                  value={trendMaWindow}
                  onChange={(e) => setTrendMaWindow(e.target.value)}
                  className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-2 py-1.5 text-xs text-slate-100"
                />
              </div>
            </div>
          ) : strategy === "sma_crossover" ? (
            <div className="grid grid-cols-2 gap-1.5">
              <div>
                <label htmlFor="bt-short" className="block text-[11px] text-slate-400">
                  단기 SMA
                </label>
                <input
                  id="bt-short"
                  name="short_window"
                  type="number"
                  min="2"
                  max="100"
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
                  name="long_window"
                  type="number"
                  min="3"
                  max="250"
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
                  name="rsi_period"
                  type="number"
                  min="2"
                  max="100"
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
                  name="rsi_oversold"
                  type="number"
                  min="1"
                  max="49"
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
                  name="rsi_overbought"
                  type="number"
                  min="51"
                  max="99"
                  value={rsiOverbought}
                  onChange={(e) => setRsiOverbought(e.target.value)}
                  className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-1.5 py-1.5 text-xs text-slate-100"
                />
              </div>
            </div>
          )}
        </div>

        <div className="mt-3 grid grid-cols-2 gap-3 border-t border-slate-800/80 pt-3 md:grid-cols-4">
          <div>
            <label htmlFor="bt-sl-atr" className="block text-[11px] text-slate-400">
              ATR 손절 배수 (0=해제)
            </label>
            <input
              id="bt-sl-atr"
              type="number"
              min="0"
              max="10"
              step="0.5"
              value={stopLossAtr}
              onChange={(e) => setStopLossAtr(e.target.value)}
              className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-100"
            />
          </div>
          <div>
            <label htmlFor="bt-ts-atr" className="block text-[11px] text-slate-400">
              ATR 트레일링 스탑
            </label>
            <input
              id="bt-ts-atr"
              type="number"
              min="0"
              max="10"
              step="0.5"
              value={trailingStopAtr}
              onChange={(e) => setTrailingStopAtr(e.target.value)}
              className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-100"
            />
          </div>
          <div>
            <label htmlFor="bt-tvol" className="block text-[11px] text-slate-400">
              연 변동성 타겟 % (0=전액)
            </label>
            <input
              id="bt-tvol"
              type="number"
              min="0"
              max="100"
              step="1"
              value={targetVolPct}
              onChange={(e) => setTargetVolPct(e.target.value)}
              className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-100"
            />
          </div>
          <div className="flex items-end pb-1.5">
            <label className="inline-flex cursor-pointer items-center gap-2 text-xs text-slate-200">
              <input
                type="checkbox"
                checked={useRegimeFilter}
                onChange={(e) => setUseRegimeFilter(e.target.checked)}
                className="rounded border-slate-700 bg-slate-950 text-emerald-500"
              />
              하락장 매매 중단 (추세 필터)
            </label>
          </div>
        </div>
      </form>

      {compareResult && (
        <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
          <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
            <div>
              <h3 className="text-sm font-semibold text-slate-100">
                4개 전략 동일 조건 비교 ({compareResult.symbol}, {compareResult.days}거래일)
              </h3>
              <p className="text-xs text-slate-400">
                단순 보유(Buy &amp; Hold) 수익률: {formatSignedPct(compareResult.benchmark_return_pct)}
              </p>
            </div>
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-slate-800 text-slate-400">
                <tr>
                  <th scope="col" className="py-2 pr-3">전략</th>
                  <th scope="col" className="py-2 pr-3 text-right">수익률 (Alpha)</th>
                  <th scope="col" className="py-2 pr-3 text-right">MDD</th>
                  <th scope="col" className="py-2 pr-3 text-right">샤프 / 칼마</th>
                  <th scope="col" className="py-2 pr-3 text-right">손익비 (PF)</th>
                  <th scope="col" className="py-2 pr-3 text-right">거래(손절)</th>
                  <th scope="col" className="py-2 text-right">적용</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/70">
                {compareResult.entries.map((entry) => {
                  const isRec = entry.strategy === compareResult.recommended_strategy;
                  return (
                    <tr key={entry.strategy}>
                      <td className="py-2 pr-3 font-medium text-slate-100">
                        <span>{entry.label}</span>
                        {isRec && (
                          <span className="ml-2 rounded bg-emerald-500/20 px-1.5 py-0.5 text-[10px] font-bold text-emerald-300">
                            최고 점수
                          </span>
                        )}
                      </td>
                      <td className={`py-2 pr-3 text-right font-semibold ${krxColorClass(entry.total_return_pct)}`}>
                        {formatSignedPct(entry.total_return_pct)}{" "}
                        <span className="text-[11px] font-normal text-slate-400">
                          ({formatSignedPct(entry.excess_return_pct)})
                        </span>
                      </td>
                      <td className="py-2 pr-3 text-right text-blue-400">
                        -{entry.max_drawdown_pct.toFixed(2)}%
                      </td>
                      <td className="py-2 pr-3 text-right text-slate-200">
                        {entry.sharpe_ratio.toFixed(2)} / {entry.calmar_ratio.toFixed(2)}
                      </td>
                      <td className="py-2 pr-3 text-right text-slate-200">
                        {entry.profit_factor.toFixed(2)}
                      </td>
                      <td className="py-2 pr-3 text-right text-slate-300">
                        {entry.total_trades}회 ({entry.stopped_out_trades})
                      </td>
                      <td className="py-2 text-right">
                        <button
                          type="button"
                          onClick={() => handleApplyToBot(entry.strategy)}
                          className="rounded bg-slate-800 px-2.5 py-1 text-[11px] font-semibold text-emerald-300 hover:bg-slate-700"
                        >
                          봇에 적용
                        </button>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {walkForwardResult && (
        <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
          <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
            <div>
              <h3 className="text-sm font-semibold text-slate-100">
                Walk-Forward 과최적화 검증 ({walkForwardResult.n_splits}-Fold OOS)
              </h3>
              <p className="mt-0.5 text-xs text-slate-300">
                {walkForwardResult.verdict_summary}
              </p>
            </div>
            <span
              className={`rounded-full border px-2.5 py-1 text-[11px] font-bold ${OVERFIT_BADGE[walkForwardResult.overfit_risk].cls}`}
            >
              {OVERFIT_BADGE[walkForwardResult.overfit_risk].label}
            </span>
          </div>

          <div className="mb-3 grid grid-cols-2 gap-2 text-xs md:grid-cols-4">
            <div className="rounded-lg bg-slate-950/60 p-2.5">
              <p className="text-slate-400">평균 IS / OOS 샤프</p>
              <p className="mt-0.5 font-bold text-slate-100">
                {walkForwardResult.avg_in_sample_sharpe.toFixed(2)} →{" "}
                {walkForwardResult.avg_out_of_sample_sharpe.toFixed(2)}
              </p>
            </div>
            <div className="rounded-lg bg-slate-950/60 p-2.5">
              <p className="text-slate-400">OOS 누적 수익률</p>
              <p className={`mt-0.5 font-bold ${krxColorClass(walkForwardResult.combined_oos_return_pct)}`}>
                {formatSignedPct(walkForwardResult.combined_oos_return_pct)}
              </p>
            </div>
            <div className="rounded-lg bg-slate-950/60 p-2.5">
              <p className="text-slate-400">OOS 초과수익 (Alpha)</p>
              <p className={`mt-0.5 font-bold ${krxColorClass(walkForwardResult.combined_oos_excess_pct)}`}>
                {formatSignedPct(walkForwardResult.combined_oos_excess_pct)}
              </p>
            </div>
            <div className="rounded-lg bg-slate-950/60 p-2.5">
              <p className="text-slate-400">최악 구간 MDD (거래 수)</p>
              <p className="mt-0.5 font-bold text-blue-400">
                -{walkForwardResult.worst_oos_mdd_pct.toFixed(2)}% ({walkForwardResult.total_oos_trades}회)
              </p>
            </div>
          </div>

          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-slate-800 text-slate-400">
                <tr>
                  <th scope="col" className="py-1.5 pr-3">구간</th>
                  <th scope="col" className="py-1.5 pr-3">학습 기간</th>
                  <th scope="col" className="py-1.5 pr-3">미지 검증(OOS) 기간</th>
                  <th scope="col" className="py-1.5 pr-3 text-right">학습 샤프</th>
                  <th scope="col" className="py-1.5 pr-3 text-right">OOS 수익률</th>
                  <th scope="col" className="py-1.5 text-right">OOS MDD</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/70">
                {walkForwardResult.folds.map((fold) => (
                  <tr key={fold.fold}>
                    <td className="py-1.5 pr-3 font-medium text-slate-200">Fold {fold.fold}</td>
                    <td className="py-1.5 pr-3 text-slate-400">
                      {fold.train_start} ~ {fold.train_end}
                    </td>
                    <td className="py-1.5 pr-3 text-slate-200">
                      {fold.test_start} ~ {fold.test_end}
                    </td>
                    <td className="py-1.5 pr-3 text-right text-slate-300">
                      {fold.in_sample_sharpe.toFixed(2)}
                    </td>
                    <td className={`py-1.5 pr-3 text-right font-semibold ${krxColorClass(fold.out_of_sample_return_pct)}`}>
                      {formatSignedPct(fold.out_of_sample_return_pct)}
                    </td>
                    <td className="py-1.5 text-right text-blue-400">
                      -{fold.out_of_sample_mdd_pct.toFixed(2)}%
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {result && (
        <>
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
            <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
              <p className="text-xs text-slate-400">총 수익률</p>
              <p className={`mt-1 text-lg font-bold ${krxColorClass(result.total_return_pct)}`}>
                {formatSignedPct(result.total_return_pct)}
              </p>
              <p className="text-[11px] text-slate-500">
                최종 자산 {formatKRW(result.final_equity)} · B&amp;H{" "}
                {formatSignedPct(benchmarkReturn)} (Alpha {formatSignedPct(excessReturn)})
              </p>
            </div>
            <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
              <p className="text-xs text-slate-400">최대 낙폭 (MDD)</p>
              <p className="mt-1 text-lg font-bold text-blue-400">
                -{result.max_drawdown_pct.toFixed(2)}%
              </p>
              <p className="text-[11px] text-slate-500">
                연환산 CAGR {formatSignedPct(result.cagr_pct)} · Calmar {calmarRatio.toFixed(2)}
              </p>
            </div>
            <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
              <p className="text-xs text-slate-400">샤프 지수</p>
              <p className="mt-1 text-lg font-bold text-slate-100">
                {result.sharpe_ratio.toFixed(2)}
              </p>
              <p className="text-[11px] text-slate-500">
                손익비(PF) {profitFactor.toFixed(2)} · 1회 기대값 {formatSignedPct(expectancyPct)}
              </p>
            </div>
            <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
              <p className="text-xs text-slate-400">승률</p>
              <p className="mt-1 text-lg font-bold text-emerald-400">
                {result.win_rate_pct.toFixed(1)}%
              </p>
              <p className="text-[11px] text-slate-500">
                총 {result.total_trades}회 매매 (방어청산 {stoppedTrades}회)
              </p>
            </div>
          </div>

          <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
            <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
              <h3 className="text-sm font-semibold text-slate-200">
                자산 곡선 (Equity Curve)
              </h3>
              <div className="flex items-center gap-3 text-[11px] text-slate-400">
                <span className="inline-flex items-center gap-1.5">
                  <span className="inline-block h-0.5 w-4 bg-emerald-500" />
                  전략 자산
                </span>
                {benchmarkPath && (
                  <span className="inline-flex items-center gap-1.5">
                    <span className="inline-block h-0.5 w-4 border-t border-dashed border-slate-400" />
                    단순 보유 (Buy &amp; Hold)
                  </span>
                )}
              </div>
            </div>
            <svg
              viewBox="0 0 700 180"
              className="w-full"
              role="img"
              aria-label={`${result.symbol} 백테스트 자산 곡선`}
            >
              {benchmarkPath && (
                <path
                  d={benchmarkPath}
                  fill="none"
                  stroke="#64748b"
                  strokeWidth="1.5"
                  strokeDasharray="5 4"
                />
              )}
              {strategyPath && (
                <path
                  d={strategyPath}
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
                      <th scope="col" className="py-2 pr-3">진입일</th>
                      <th scope="col" className="py-2 pr-3">청산일</th>
                      <th scope="col" className="py-2 pr-3 text-right">진입가</th>
                      <th scope="col" className="py-2 pr-3 text-right">청산가</th>
                      <th scope="col" className="py-2 pr-3 text-right">수량</th>
                      <th scope="col" className="py-2 pr-3 text-center">사유</th>
                      <th scope="col" className="py-2 text-right">손익 (수익률)</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-800/70">
                    {result.trades.map((trade, idx) => {
                      const reason =
                        EXIT_REASON_LABELS[trade.exit_reason ?? "SIGNAL"] ??
                        EXIT_REASON_LABELS.SIGNAL;
                      return (
                        <tr key={`${trade.entry_date}-${trade.exit_date}-${idx}`}>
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
                          <td className="py-2 pr-3 text-center">
                            <span className={`rounded px-1.5 py-0.5 text-[10px] font-semibold ${reason.cls}`}>
                              {reason.label}
                            </span>
                          </td>
                          <td className={`py-2 text-right font-semibold ${krxColorClass(trade.pnl)}`}>
                            {formatSignedKRW(trade.pnl)} ({formatSignedPct(trade.return_pct)})
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        </>
      )}

      <p className="text-[11px] text-slate-500">
        안내: 어떠한 퀀트 전략도 미래 수익을 100% 보장하지 않습니다. 실전 투입 전 반드시 Walk-Forward 과최적화 검증과 키움 모의투자 전진 검증을 거쳐 손실 위험을 확인하세요.
      </p>
    </section>
  );
}
