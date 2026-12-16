"use client";

import { useState } from "react";
import {
  ChevronDown,
  ChevronUp,
  Cloud,
  FileText,
  RefreshCw,
  ShieldCheck,
  TrendingUp,
} from "lucide-react";

import { formatKRW, formatSignedKRW, formatSignedPct, krxColorClass } from "@/lib/format";
import type {
  ArenaArmReport,
  ArenaReportSummary,
  DailyPostMortem,
  ExperimentReportResponse,
  PreMarketStrategyPlan,
  PublishedReportSnapshot,
  StockPostMortem,
} from "@/lib/types";

interface DailyReportDashboardProps {
  report: ExperimentReportResponse | null;
  loading: boolean;
  selectedDate: string;
  onSelectDate: (date: string) => void;
  onRefresh: () => void;
}

function formatKstTimestamp(iso: string): string {
  try {
    const dt = new Date(iso);
    if (Number.isNaN(dt.getTime())) return iso;
    return dt.toLocaleString("ko-KR", {
      timeZone: "Asia/Seoul",
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
    });
  } catch {
    return iso;
  }
}

function actionBadgeStyle(action: string): { label: string; cls: string } {
  if (action === "EOD_FLATTEN") {
    return { label: "당일청산", cls: "border-amber-500/40 bg-amber-500/15 text-amber-200" };
  }
  if (action === "EOD_CUTOFF_SKIP") {
    return { label: "진입마감", cls: "border-slate-700 bg-slate-800 text-slate-300" };
  }
  if (action === "SKIP_STOPPED_TODAY") {
    return { label: "당일재진입금지", cls: "border-amber-500/30 bg-amber-500/10 text-amber-300" };
  }
  if (action === "EOD_FLAT_SKIP") {
    return { label: "마감생략", cls: "border-slate-700 bg-slate-800 text-slate-300" };
  }
  if (action.includes("BUY")) {
    return { label: action, cls: "border-red-500/40 bg-red-500/15 text-red-300" };
  }
  if (
    action.includes("SELL") &&
    action !== "SKIP_SELL" &&
    action !== "SELL_WATCH"
  ) {
    return { label: action, cls: "border-blue-500/40 bg-blue-500/15 text-blue-300" };
  }
  if (
    action.includes("STOP") ||
    action.includes("EXIT") ||
    action.includes("BLOCKED")
  ) {
    return { label: action, cls: "border-amber-500/40 bg-amber-500/15 text-amber-200" };
  }
  if (action === "SELL_WATCH") {
    return { label: "매도/관망", cls: "border-blue-500/30 bg-blue-500/10 text-blue-300" };
  }
  return { label: action, cls: "border-slate-700 bg-slate-800 text-slate-300" };
}

function tuningBadgeStyle(action: string): string {
  if (action === "DEFENSE_TIGHTEN") return "border-red-500/40 bg-red-500/15 text-red-300";
  if (action === "SWITCH_STRATEGY") return "border-indigo-500/40 bg-indigo-500/15 text-indigo-300";
  if (action === "TUNE_PARAMS") return "border-emerald-500/40 bg-emerald-500/15 text-emerald-300";
  return "border-slate-600 bg-slate-800 text-slate-200";
}

function newsBiasBadge(bias: string, score: number): { label: string; cls: string } {
  const txt = `${score >= 0 ? "+" : ""}${score.toFixed(2)}`;
  if (bias === "BULLISH") return { label: `호재 ${txt}`, cls: "bg-red-500/15 text-red-300" };
  if (bias === "BEARISH") return { label: `악재 ${txt}`, cls: "bg-blue-500/15 text-blue-300" };
  return { label: `중립 ${txt}`, cls: "bg-slate-800 text-slate-300" };
}

function phaseBadge(
  phase?: PublishedReportSnapshot["report_phase"]
): { label: string; cls: string } {
  if (phase === "premarket") {
    return {
      label: "장 시작 전 전략 브리핑",
      cls: "border-indigo-500/40 bg-indigo-500/15 text-indigo-200",
    };
  }
  if (phase === "intraday_trade") {
    return {
      label: "장중 자동매매 반영",
      cls: "border-amber-500/40 bg-amber-500/15 text-amber-200",
    };
  }
  return {
    label: "장 마감 최종 보고서",
    cls: "border-slate-700 bg-slate-800 text-slate-200",
  };
}

function stanceBadgeStyle(stance: PreMarketStrategyPlan["market_stance"]): string {
  if (stance === "DEFENSIVE_HOLD") return "border-red-500/40 bg-red-500/15 text-red-300";
  if (stance === "AGGRESSIVE") return "border-emerald-500/40 bg-emerald-500/15 text-emerald-300";
  if (stance === "SELECTIVE_BUY") return "border-amber-500/40 bg-amber-500/15 text-amber-200";
  return "border-slate-600 bg-slate-800 text-slate-200";
}

function gradeBadgeStyle(grade: DailyPostMortem["overall_grade"]): string {
  if (grade === "A") return "border-emerald-500/40 bg-emerald-500/15 text-emerald-300";
  if (grade === "B") return "border-sky-500/40 bg-sky-500/15 text-sky-300";
  if (grade === "C") return "border-amber-500/40 bg-amber-500/15 text-amber-200";
  return "border-red-500/40 bg-red-500/15 text-red-300";
}

function postMortemVerdictStyle(verdict: StockPostMortem["verdict"]): string {
  if (verdict === "HIT") return "border-emerald-500/40 bg-emerald-500/15 text-emerald-300";
  if (verdict === "MISS_LOSS") return "border-red-500/40 bg-red-500/15 text-red-300";
  if (verdict === "MISS_OPPORTUNITY") return "border-amber-500/40 bg-amber-500/15 text-amber-200";
  return "border-slate-700 bg-slate-800 text-slate-300";
}

function plannedCategoryLabel(category: StockPostMortem["planned_category"]): string {
  if (category === "BUY_CANDIDATE") return "매수후보";
  if (category === "AVOID_OR_SELL") return "주의/보류";
  return "중립관망";
}

function EquityProgressChart({ snapshot }: { snapshot: PublishedReportSnapshot }) {
  const points = snapshot.daily_snapshots;
  if (points.length < 2) return null;

  const w = 680;
  const h = 160;
  const allVals = points.flatMap((p) => [p.cumulative_return_pct, p.benchmark_cum_return_pct]);
  const minVal = Math.min(...allVals, -1);
  const maxVal = Math.max(...allVals, 1);
  const span = Math.max(maxVal - minVal, 0.5);

  const toPath = (getVal: (pt: (typeof points)[number]) => number) =>
    points
      .map((pt, idx) => {
        const x = (idx / (points.length - 1)) * w;
        const y = h - 14 - ((getVal(pt) - minVal) / span) * (h - 28);
        return `${idx === 0 ? "M" : "L"} ${x.toFixed(1)} ${y.toFixed(1)}`;
      })
      .join(" ");

  return (
    <div className="mb-3 rounded-lg border border-slate-800 bg-slate-950/70 p-3">
      <div className="mb-2 flex items-center justify-between text-[11px] text-slate-400">
        <span>30일 누적 수익률 vs KOSPI 8종목 단순보유(B&amp;H)</span>
        <div className="flex items-center gap-3">
          <span className="inline-flex items-center gap-1 text-emerald-300">
            <span className="h-2 w-2 rounded-full bg-emerald-400" /> 전략 누적 수익률
          </span>
          <span className="inline-flex items-center gap-1 text-slate-400">
            <span className="h-2 w-2 rounded-full bg-slate-500" /> 단순 보유(B&amp;H)
          </span>
        </div>
      </div>
      <svg viewBox={`0 0 ${w} ${h}`} className="h-36 w-full" aria-label="누적 수익률 추이 차트">
        <path d={toPath((p) => p.benchmark_cum_return_pct)} fill="none" stroke="#64748b" strokeWidth="2" strokeDasharray="4 4" />
        <path d={toPath((p) => p.cumulative_return_pct)} fill="none" stroke="#34d399" strokeWidth="2.5" />
      </svg>
    </div>
  );
}

const ARENA_LINE_COLORS = ["#34d399", "#38bdf8", "#fbbf24", "#a78bfa", "#fb7185"];

function ArenaComparisonChart({ arena }: { arena: ArenaReportSummary }) {
  const armsWithHistory = arena.leaderboard.filter((a) => a.daily_snapshots.length >= 2);
  if (armsWithHistory.length === 0) return null;

  const w = 680;
  const h = 160;
  const allVals = armsWithHistory.flatMap((a) =>
    a.daily_snapshots.flatMap((p) => [p.cumulative_return_pct, p.benchmark_cum_return_pct])
  );
  const minVal = Math.min(...allVals, -1);
  const maxVal = Math.max(...allVals, 1);
  const span = Math.max(maxVal - minVal, 0.5);

  const buildPath = (pts: ArenaArmReport["daily_snapshots"], pick: (pt: ArenaArmReport["daily_snapshots"][number]) => number) =>
    pts
      .map((pt, idx) => {
        const x = (idx / (pts.length - 1)) * w;
        const y = h - 14 - ((pick(pt) - minVal) / span) * (h - 28);
        return `${idx === 0 ? "M" : "L"} ${x.toFixed(1)} ${y.toFixed(1)}`;
      })
      .join(" ");

  const benchmarkPts = armsWithHistory[0].daily_snapshots;

  return (
    <div className="mb-3 rounded-lg border border-slate-800 bg-slate-950/70 p-3">
      <div className="mb-2 flex flex-wrap items-center justify-between gap-2 text-[11px] text-slate-400">
        <span>5전략 누적 수익률 비교 vs 8종목 B&amp;H</span>
        <div className="flex flex-wrap items-center gap-3">
          {armsWithHistory.map((arm, idx) => (
            <span key={arm.arm_id} className="inline-flex items-center gap-1 text-slate-200">
              <span
                className="h-2 w-2 rounded-full"
                style={{ backgroundColor: ARENA_LINE_COLORS[idx % ARENA_LINE_COLORS.length] }}
              />
              {arm.label}
            </span>
          ))}
          <span className="inline-flex items-center gap-1 text-slate-400">
            <span className="h-2 w-2 rounded-full bg-slate-500" /> B&amp;H
          </span>
        </div>
      </div>
      <svg viewBox={`0 0 ${w} ${h}`} className="h-36 w-full" aria-label="5전략 누적 수익률 비교 차트">
        <path
          d={buildPath(benchmarkPts, (p) => p.benchmark_cum_return_pct)}
          fill="none"
          stroke="#64748b"
          strokeWidth="1.5"
          strokeDasharray="4 4"
        />
        {armsWithHistory.map((arm, idx) => (
          <path
            key={arm.arm_id}
            d={buildPath(arm.daily_snapshots, (p) => p.cumulative_return_pct)}
            fill="none"
            stroke={ARENA_LINE_COLORS[idx % ARENA_LINE_COLORS.length]}
            strokeWidth={idx === 0 ? "2.5" : "1.8"}
          />
        ))}
      </svg>
    </div>
  );
}

export function DailyReportDashboard({
  report,
  loading,
  selectedDate,
  onSelectDate,
  onRefresh,
}: DailyReportDashboardProps) {
  const [markdownOpen, setMarkdownOpen] = useState(false);
  const [selectedArmId, setSelectedArmId] = useState<string | null>(null);

  if (loading && !report) {
    return (
      <section className="rounded-xl border border-slate-800 bg-slate-900/70 p-8 text-center text-sm text-slate-400">
        로컬 키움 모의투자 일일 보고서를 불러오는 중입니다...
      </section>
    );
  }

  if (!report || !report.available) {
    return (
      <section className="rounded-xl border border-slate-800 bg-slate-900/70 p-8 text-center">
        <FileText className="mx-auto mb-2 h-8 w-8 text-slate-500" aria-hidden="true" />
        <h2 className="text-base font-semibold text-slate-100">
          아직 업로드된 일일 운용 보고서가 없습니다
        </h2>
        <p className="mt-1 text-xs text-slate-400">
          {report && !report.available
            ? report.message
            : "로컬에서 자동매매 또는 일일 리뷰를 실행하면 보고서가 Vercel로 자동 동기화됩니다."}
        </p>
        <button
          type="button"
          onClick={onRefresh}
          className="mt-4 inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-800 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-700"
        >
          <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
          다시 불러오기
        </button>
      </section>
    );
  }

  const { account, strategy, global_intel: intel } = report;
  const cashWeightPct =
    account.total_equity > 0 ? (account.cash / account.total_equity) * 100 : 100;
  const latestTuning =
    report.tuning_history.length > 0
      ? report.tuning_history[report.tuning_history.length - 1]
      : null;

  return (
    <div className="space-y-5">
      {/* Top Status Banner */}
      <section className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <div className="flex flex-wrap items-center gap-2">
              <FileText className="h-4 w-4 text-emerald-400" aria-hidden="true" />
              <h2 className="text-base font-semibold text-slate-100">
                로컬 키움 모의투자 일일 운용 리포트
              </h2>
              <span className="rounded-full border border-emerald-500/40 bg-emerald-500/15 px-2.5 py-0.5 text-[11px] font-bold text-emerald-300">
                Day {report.day_number}/{report.total_days}
              </span>
              <span
                className={`rounded-full border px-2.5 py-0.5 text-[11px] font-semibold ${phaseBadge(
                  report.report_phase
                ).cls}`}
              >
                {phaseBadge(report.report_phase).label}
              </span>
              <span className="inline-flex items-center gap-1 rounded-full border border-slate-700 bg-slate-950 px-2.5 py-0.5 text-[11px] text-slate-300">
                <ShieldCheck className="h-3 w-3 text-emerald-400" aria-hidden="true" />
                {account.account_label}
              </span>
              <span className="inline-flex items-center gap-1 rounded-full border border-sky-500/30 bg-sky-500/10 px-2.5 py-0.5 text-[11px] text-sky-300">
                <Cloud className="h-3 w-3" aria-hidden="true" />
                {report.source === "vercel_blob"
                  ? "Vercel Private Blob 동기화"
                  : "로컬 보고서"}
              </span>
            </div>
            <p className="mt-1 text-xs text-slate-400">
              기준일 {report.report_date} · 최근 동기화 {formatKstTimestamp(report.published_at)} · 기간{" "}
              {report.start_date} ~ {report.end_date}
            </p>
          </div>

          <div className="flex items-center gap-2">
            <select
              aria-label="보고서 날짜 선택"
              value={selectedDate || report.report_date}
              onChange={(e) => onSelectDate(e.target.value)}
              className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-100"
            >
              {(report.available_dates.length > 0
                ? report.available_dates
                : [report.report_date]
              ).map((dt) => (
                <option key={dt} value={dt}>
                  {dt}
                </option>
              ))}
            </select>
            <button
              type="button"
              disabled={loading}
              onClick={onRefresh}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-800 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-700 disabled:opacity-40"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} aria-hidden="true" />
              새로고침
            </button>
          </div>
        </div>
      </section>

      {/* Account Overview KPI Cards */}
      <section aria-label="키움 모의계좌 요약" className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
          <p className="text-xs text-slate-400">총 평가자산 (실제 모의계좌)</p>
          <p className="mt-1 text-xl font-bold text-slate-100">{formatKRW(account.total_equity)}</p>
          <p className="mt-0.5 text-[11px] text-slate-500">
            주식 평가액 {formatKRW(account.invested_value)}
          </p>
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
          <p className="text-xs text-slate-400">주문 가능 예수금</p>
          <p className="mt-1 text-xl font-bold text-slate-100">{formatKRW(account.cash)}</p>
          <p className="mt-0.5 text-[11px] text-slate-500">현금 비중 {cashWeightPct.toFixed(1)}%</p>
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
          <p className="text-xs text-slate-400">누적 / 일간 수익률</p>
          <p className={`mt-1 text-xl font-bold ${krxColorClass(account.cumulative_return_pct)}`}>
            {formatSignedPct(account.cumulative_return_pct)}
          </p>
          <p className="mt-0.5 text-[11px] text-slate-400">
            일간 {formatSignedPct(account.daily_return_pct)} · B&amp;H 대비{" "}
            <span className={krxColorClass(account.alpha_pct)}>
              {account.alpha_pct >= 0 ? "+" : ""}
              {account.alpha_pct.toFixed(2)}%p
            </span>
          </p>
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
          <p className="text-xs text-slate-400">최대 낙폭 (MDD) &amp; 보유</p>
          <p className="mt-1 text-xl font-bold text-amber-300">-{account.mdd_pct.toFixed(2)}%</p>
          <p className="mt-0.5 text-[11px] text-slate-400">
            보유 종목 {account.positions.length}개 · 미실현{" "}
            {formatSignedKRW(account.unrealized_pnl)}
          </p>
        </div>
      </section>

      {/* 5-Strategy Parallel Arena Leaderboard */}
      {report.arena && report.arena.leaderboard.length > 0 && (() => {
        const arena = report.arena;
        const leaderArm =
          arena.leaderboard.find((a) => a.arm_id === arena.leader_arm_id) ?? arena.leaderboard[0];
        const selectedArm =
          arena.leaderboard.find((a) => a.arm_id === selectedArmId) ?? arena.leaderboard[0];
        return (
          <section
            aria-label="5전략 아레나 비교 리더보드"
            className="rounded-xl border border-emerald-500/30 bg-slate-900/80 p-4"
          >
            <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
              <div>
                <h3 className="text-sm font-semibold text-slate-100">
                  5억 원 · 5전략 병렬 아레나 리더보드
                </h3>
                <p className="mt-0.5 text-xs text-slate-400">
                  동일 실시간 시세·뉴스·수급으로 5개 전략을 각 1억 원 독립 원장에서 동시 검증합니다.
                </p>
              </div>
              <div className="flex flex-wrap items-center gap-2 text-[11px]">
                <span className="rounded-full border border-slate-700 bg-slate-950 px-2.5 py-0.5 text-slate-200">
                  총 시드 {formatKRW(arena.total_initial_capital)} ({arena.arm_count}전략 분할)
                </span>
                {leaderArm && (
                  <span className="rounded-full border border-emerald-500/40 bg-emerald-500/15 px-2.5 py-0.5 font-semibold text-emerald-300">
                    현재 1위: {leaderArm.label} ({formatSignedPct(leaderArm.cumulative_return_pct)})
                  </span>
                )}
              </div>
            </div>

            <ArenaComparisonChart arena={arena} />

            <div className="overflow-x-auto rounded-lg border border-slate-800 bg-slate-950/60 p-2">
              <table className="w-full text-left text-xs">
                <thead>
                  <tr className="border-b border-slate-800 text-[11px] text-slate-400">
                    <th className="py-2 pr-2">순위</th>
                    <th className="py-2 pr-3">전략 (클릭하여 상세 보기)</th>
                    <th className="py-2 pr-3 text-right">총 평가자산</th>
                    <th className="py-2 pr-3 text-right">일간</th>
                    <th className="py-2 pr-3 text-right">누적</th>
                    <th className="py-2 pr-3 text-right">B&amp;H Alpha</th>
                    <th className="py-2 pr-3 text-right">MDD</th>
                    <th className="py-2 pr-3 text-right">현금비중</th>
                    <th className="py-2 pr-3 text-right">보유/체결</th>
                    <th className="py-2 text-center">등급</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800/70">
                  {arena.leaderboard.map((arm) => {
                    const isSelected = selectedArm?.arm_id === arm.arm_id;
                    const armCashPct =
                      arm.total_equity > 0 ? (arm.cash / arm.total_equity) * 100 : 100;
                    return (
                      <tr
                        key={arm.arm_id}
                        className={isSelected ? "bg-emerald-500/10" : "hover:bg-slate-900/70"}
                      >
                        <td className="py-2 pr-2 font-bold text-slate-200">#{arm.rank}</td>
                        <td className="py-2 pr-3">
                          <button
                            type="button"
                            onClick={() => setSelectedArmId(arm.arm_id)}
                            className="text-left focus:outline-none"
                          >
                            <div className="flex flex-wrap items-center gap-1.5">
                              <span className="font-semibold text-slate-100 underline-offset-2 hover:underline">
                                {arm.label}
                              </span>
                              {arm.auto_tune && (
                                <span className="rounded border border-emerald-500/40 bg-emerald-500/15 px-1.5 py-0.5 text-[10px] text-emerald-300">
                                  자율학습
                                </span>
                              )}
                              {arm.eod_flatten && (
                                <span className="rounded border border-amber-500/40 bg-amber-500/15 px-1.5 py-0.5 text-[10px] text-amber-200">
                                  당일청산
                                </span>
                              )}
                            </div>
                            <p className="mt-0.5 text-[10px] text-slate-400">{arm.params_summary}</p>
                          </button>
                        </td>
                        <td className="py-2 pr-3 text-right font-semibold text-slate-100 whitespace-nowrap">
                          {formatKRW(arm.total_equity)}
                        </td>
                        <td className={`py-2 pr-3 text-right whitespace-nowrap ${krxColorClass(arm.daily_return_pct)}`}>
                          {formatSignedPct(arm.daily_return_pct)}
                        </td>
                        <td className={`py-2 pr-3 text-right font-bold whitespace-nowrap ${krxColorClass(arm.cumulative_return_pct)}`}>
                          {formatSignedPct(arm.cumulative_return_pct)}
                        </td>
                        <td className={`py-2 pr-3 text-right whitespace-nowrap ${krxColorClass(arm.alpha_pct)}`}>
                          {arm.alpha_pct >= 0 ? "+" : ""}
                          {arm.alpha_pct.toFixed(2)}%p
                        </td>
                        <td className="py-2 pr-3 text-right text-amber-300 whitespace-nowrap">
                          -{arm.mdd_pct.toFixed(2)}%
                        </td>
                        <td className="py-2 pr-3 text-right text-slate-300 whitespace-nowrap">
                          {armCashPct.toFixed(1)}%
                        </td>
                        <td className="py-2 pr-3 text-right text-slate-300 whitespace-nowrap">
                          {arm.open_positions_count}종목 / {arm.trades_today}건
                        </td>
                        <td className="py-2 text-center font-bold text-slate-200">
                          {arm.post_mortem_grade || "-"}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>

            {selectedArm && (
              <div className="mt-3 rounded-lg border border-slate-800 bg-slate-950/70 p-3 text-xs">
                <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <span className="font-semibold text-emerald-300">
                      선택 전략 상세: {selectedArm.label}
                    </span>
                    <span className="ml-2 text-[11px] text-slate-400">
                      ({selectedArm.arm_id} · {selectedArm.strategy_label})
                    </span>
                    <p className="mt-0.5 text-[11px] text-slate-400">{selectedArm.description}</p>
                  </div>
                  <div className="flex flex-wrap gap-3 text-[11px] text-slate-300">
                    <span>시드 {formatKRW(selectedArm.initial_capital)}</span>
                    <span className={krxColorClass(selectedArm.realized_pnl)}>
                      실현 {formatSignedKRW(selectedArm.realized_pnl)}
                    </span>
                    <span className={krxColorClass(selectedArm.unrealized_pnl)}>
                      평가 {formatSignedKRW(selectedArm.unrealized_pnl)}
                    </span>
                    <span>수수료 {formatKRW(selectedArm.total_fees_paid)}</span>
                    <span>누적체결 {selectedArm.total_trades}건</span>
                  </div>
                </div>

                <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
                  <div className="rounded border border-slate-800/80 bg-slate-900/60 p-2.5">
                    <p className="mb-1.5 text-[11px] font-semibold text-slate-300">
                      보유 포지션 ({selectedArm.positions.length}종목)
                    </p>
                    {selectedArm.positions.length === 0 ? (
                      <p className="text-[11px] text-slate-500">보유 종목 없음 (예수금 대기)</p>
                    ) : (
                      <ul className="space-y-1 text-[11px]">
                        {selectedArm.positions.map((pos) => (
                          <li key={pos.symbol} className="flex items-center justify-between">
                            <span className="text-slate-200">
                              {pos.name}({pos.symbol}) {pos.quantity}주 @ {formatKRW(pos.avg_price)}
                            </span>
                            <span className={krxColorClass(pos.unrealized_pnl)}>
                              {formatSignedKRW(pos.unrealized_pnl)} ({formatSignedPct(pos.return_pct)})
                            </span>
                          </li>
                        ))}
                      </ul>
                    )}
                  </div>

                  <div className="rounded border border-slate-800/80 bg-slate-900/60 p-2.5">
                    <p className="mb-1.5 text-[11px] font-semibold text-slate-300">
                      당일 전략 판단·체결 ({selectedArm.today_actions.length}건)
                    </p>
                    {selectedArm.today_actions.length === 0 ? (
                      <p className="text-[11px] text-slate-500">당일 판단 로그가 없습니다.</p>
                    ) : (
                      <ul className="max-h-32 space-y-1 overflow-y-auto text-[11px]">
                        {selectedArm.today_actions.map((act, idx) => {
                          const badge = actionBadgeStyle(act.action);
                          return (
                            <li
                              key={`${act.symbol}-${act.action}-${idx}`}
                              className="flex items-center justify-between gap-2"
                            >
                              <span className="flex items-center gap-1.5 text-slate-200">
                                <span className={`rounded border px-1 py-0.5 text-[9px] font-bold ${badge.cls}`}>
                                  {badge.label}
                                </span>
                                {act.symbol_name}
                                {act.quantity > 0 ? ` ${act.quantity}주` : ""}
                              </span>
                              <span className="truncate text-slate-400" title={act.detail}>
                                {act.detail}
                              </span>
                            </li>
                          );
                        })}
                      </ul>
                    )}
                  </div>
                </div>
              </div>
            )}
          </section>
        );
      })()}

      {/* Strategy + Autonomous Tuning Cards */}
      {report.premarket_plan && (
        <section
          aria-label="오늘의 장전 투자 전략 브리핑"
          className="rounded-xl border border-indigo-500/30 bg-slate-900/80 p-4"
        >
          <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
            <div>
              <h3 className="text-sm font-semibold text-slate-100">
                오늘의 투자 전략 브리핑 (장 시작 전 뉴스·매크로·수급 종합)
              </h3>
              <p className="mt-0.5 text-xs text-slate-300">
                {report.premarket_plan.headline_summary}
              </p>
            </div>
            <span
              className={`rounded-full border px-2.5 py-0.5 text-[11px] font-bold ${stanceBadgeStyle(
                report.premarket_plan.market_stance
              )}`}
            >
              {report.premarket_plan.stance_label}
            </span>
          </div>

          {report.premarket_plan.key_macro_drivers.length > 0 && (
            <div className="mb-3 flex flex-wrap gap-1.5">
              {report.premarket_plan.key_macro_drivers.map((drv) => (
                <span
                  key={drv}
                  className="rounded border border-slate-800 bg-slate-950/70 px-2 py-0.5 text-[11px] text-slate-300"
                >
                  {drv}
                </span>
              ))}
            </div>
          )}

          <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
            <div className="rounded-lg border border-red-500/30 bg-slate-950/60 p-3">
              <p className="mb-2 text-xs font-semibold text-red-300">
                매수 후보 ({report.premarket_plan.buy_candidates.length})
              </p>
              {report.premarket_plan.buy_candidates.length === 0 ? (
                <p className="text-[11px] text-slate-500">조건을 충족한 매수 후보가 없습니다.</p>
              ) : (
                <ul className="space-y-2 text-xs">
                  {report.premarket_plan.buy_candidates.map((item) => (
                    <li key={item.symbol} className="rounded border border-slate-800/80 bg-slate-900/70 p-2">
                      <div className="flex items-center justify-between font-semibold text-slate-100">
                        <span>{item.name} ({item.symbol})</span>
                        <span className="text-red-300">
                          {item.composite_score >= 0 ? "+" : ""}{item.composite_score.toFixed(2)}
                        </span>
                      </div>
                      <p className="mt-0.5 text-[11px] text-slate-300">
                        현재 {formatKRW(item.current_price)} · 손절 예상 {formatKRW(item.atr_stop_price)}
                      </p>
                      <p className="mt-0.5 text-[11px] text-slate-400">{item.rationale}</p>
                    </li>
                  ))}
                </ul>
              )}
            </div>

            <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-3">
              <p className="mb-2 text-xs font-semibold text-slate-300">
                중립 관망 ({report.premarket_plan.watch_list.length})
              </p>
              {report.premarket_plan.watch_list.length === 0 ? (
                <p className="text-[11px] text-slate-500">관망 종목이 없습니다.</p>
              ) : (
                <ul className="space-y-2 text-xs">
                  {report.premarket_plan.watch_list.map((item) => (
                    <li key={item.symbol} className="rounded border border-slate-800/80 bg-slate-900/70 p-2">
                      <div className="flex items-center justify-between font-semibold text-slate-100">
                        <span>{item.name} ({item.symbol})</span>
                        <span className="text-slate-300">
                          {item.composite_score >= 0 ? "+" : ""}{item.composite_score.toFixed(2)}
                        </span>
                      </div>
                      <p className="mt-0.5 text-[11px] text-slate-400">{item.rationale}</p>
                    </li>
                  ))}
                </ul>
              )}
            </div>

            <div className="rounded-lg border border-blue-500/30 bg-slate-950/60 p-3">
              <p className="mb-2 text-xs font-semibold text-blue-300">
                매수 보류 / 주의 ({report.premarket_plan.avoid_or_sell_list.length})
              </p>
              {report.premarket_plan.avoid_or_sell_list.length === 0 ? (
                <p className="text-[11px] text-slate-500">경계 대상 종목이 없습니다.</p>
              ) : (
                <ul className="space-y-2 text-xs">
                  {report.premarket_plan.avoid_or_sell_list.map((item) => (
                    <li key={item.symbol} className="rounded border border-slate-800/80 bg-slate-900/70 p-2">
                      <div className="flex items-center justify-between font-semibold text-slate-100">
                        <span>{item.name} ({item.symbol})</span>
                        <span className="text-blue-300">
                          {item.composite_score >= 0 ? "+" : ""}{item.composite_score.toFixed(2)}
                        </span>
                      </div>
                      <p className="mt-0.5 text-[11px] text-slate-400">{item.rationale}</p>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </div>

          {report.premarket_plan.execution_rules.length > 0 && (
            <div className="mt-3 rounded-lg border border-slate-800 bg-slate-950/60 px-3 py-2 text-[11px] text-slate-300">
              <span className="mr-2 font-semibold text-indigo-300">오늘의 실행 가드레일:</span>
              {report.premarket_plan.execution_rules.join(" · ")}
            </div>
          )}

          {report.premarket_plan.carried_over_lessons &&
            report.premarket_plan.carried_over_lessons.length > 0 && (
              <div className="mt-3 rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2.5 text-xs">
                <div className="mb-1 flex flex-wrap items-center justify-between gap-2">
                  <span className="font-semibold text-amber-200">전일 복기 반영 교훈</span>
                  {report.premarket_plan.previous_review_grade && (
                    <span className="rounded border border-amber-400/30 bg-slate-950/70 px-2 py-0.5 text-[11px] text-amber-200">
                      {report.premarket_plan.previous_review_grade}
                    </span>
                  )}
                </div>
                <ul className="space-y-0.5 text-[11px] text-slate-200">
                  {report.premarket_plan.carried_over_lessons.map((lesson) => (
                    <li key={lesson}>• {lesson}</li>
                  ))}
                </ul>
              </div>
            )}
        </section>
      )}

      {/* Strategy Post-Mortem & Next-Day Self-Learning Section */}
      {report.latest_post_mortem ? (
        <section
          aria-label="오늘 전략 사후 평가 및 내일 투자 반영"
          className="rounded-xl border border-emerald-500/30 bg-slate-900/80 p-4"
        >
          <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
            <div>
              <h3 className="text-sm font-semibold text-slate-100">
                오늘 전략 사후 평가 &amp; 내일 투자 반영 (예측 vs 실제)
              </h3>
              <p className="mt-0.5 text-xs text-slate-300">
                {report.latest_post_mortem.verdict_summary}
              </p>
            </div>
            <div className="flex items-center gap-2">
              <span className="rounded border border-slate-700 bg-slate-950 px-2 py-0.5 text-[11px] text-slate-300">
                평가일 {report.latest_post_mortem.date}
              </span>
              <span
                className={`rounded-full border px-2.5 py-0.5 text-[11px] font-bold ${gradeBadgeStyle(
                  report.latest_post_mortem.overall_grade
                )}`}
              >
                등급 {report.latest_post_mortem.overall_grade}
              </span>
            </div>
          </div>

          <div className="mb-4 grid grid-cols-2 gap-2.5 lg:grid-cols-4">
            <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-3">
              <p className="text-[11px] text-slate-400">예측 방향 적중률</p>
              <p className="mt-1 text-lg font-bold text-emerald-300">
                {report.latest_post_mortem.hit_rate_pct.toFixed(1)}%
              </p>
            </div>
            <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-3">
              <p className="text-[11px] text-slate-400">매수후보 vs 보류 스프레드</p>
              <p
                className={`mt-1 text-lg font-bold ${
                  report.latest_post_mortem.selection_spread_pct != null
                    ? krxColorClass(report.latest_post_mortem.selection_spread_pct)
                    : "text-slate-300"
                }`}
              >
                {report.latest_post_mortem.selection_spread_pct != null
                  ? `${report.latest_post_mortem.selection_spread_pct >= 0 ? "+" : ""}${report.latest_post_mortem.selection_spread_pct.toFixed(2)}%p`
                  : "N/A"}
              </p>
            </div>
            <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-3">
              <p className="text-[11px] text-slate-400">실제 매수 평균 수익률</p>
              <p
                className={`mt-1 text-lg font-bold ${
                  report.latest_post_mortem.executed_buys_avg_return_pct != null
                    ? krxColorClass(report.latest_post_mortem.executed_buys_avg_return_pct)
                    : "text-slate-300"
                }`}
              >
                {report.latest_post_mortem.executed_buys_avg_return_pct != null
                  ? formatSignedPct(report.latest_post_mortem.executed_buys_avg_return_pct)
                  : "체결 없음"}
              </p>
            </div>
            <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-3">
              <p className="text-[11px] text-slate-400">8종목 평균 등락</p>
              <p
                className={`mt-1 text-lg font-bold ${krxColorClass(
                  report.latest_post_mortem.universe_avg_return_pct
                )}`}
              >
                {formatSignedPct(report.latest_post_mortem.universe_avg_return_pct)}
              </p>
            </div>
          </div>

          <div className="mb-4 overflow-x-auto rounded-lg border border-slate-800 bg-slate-950/60 p-3">
            <p className="mb-2 text-xs font-semibold text-slate-200">종목별 예측 vs 실제 채점표</p>
            <table className="w-full text-left text-xs">
              <thead>
                <tr className="border-b border-slate-800 text-[11px] text-slate-400">
                  <th className="py-1.5 pr-2">종목</th>
                  <th className="py-1.5 pr-2">장전분류</th>
                  <th className="py-1.5 pr-2 text-right">장전가 → 종가</th>
                  <th className="py-1.5 pr-2 text-right">등락</th>
                  <th className="py-1.5 pr-2">판정</th>
                  <th className="py-1.5">예상과 달랐던 원인 / 적중 근거</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/70">
                {report.latest_post_mortem.stock_reviews.map((rev) => (
                  <tr key={rev.symbol}>
                    <td className="py-2 pr-2 font-medium text-slate-100">
                      {rev.name} <span className="text-slate-500">({rev.symbol})</span>
                    </td>
                    <td className="py-2 pr-2 text-[11px] text-slate-300">
                      {plannedCategoryLabel(rev.planned_category)}
                      <span className="ml-1 text-slate-500">({rev.executed_action})</span>
                    </td>
                    <td className="py-2 pr-2 text-right text-slate-300">
                      {formatKRW(rev.planned_price)} → {formatKRW(rev.close_price)}
                    </td>
                    <td className={`py-2 pr-2 text-right font-semibold ${krxColorClass(rev.intraday_return_pct)}`}>
                      {formatSignedPct(rev.intraday_return_pct)}
                    </td>
                    <td className="py-2 pr-2">
                      <span
                        className={`inline-block rounded border px-1.5 py-0.5 text-[10px] font-bold ${postMortemVerdictStyle(
                          rev.verdict
                        )}`}
                      >
                        {rev.verdict_label}
                      </span>
                    </td>
                    <td className="py-2 text-[11px] text-slate-300">{rev.mismatch_cause}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          {report.latest_post_mortem.factor_diagnostics.length > 0 && (
            <div className="mb-4 grid grid-cols-1 gap-2.5 sm:grid-cols-2 lg:grid-cols-4">
              {report.latest_post_mortem.factor_diagnostics.map((fd) => (
                <div
                  key={fd.factor}
                  className="rounded-lg border border-slate-800 bg-slate-950/70 p-3 text-xs"
                >
                  <div className="flex items-center justify-between font-semibold text-slate-100">
                    <span>{fd.label}</span>
                    <span className="text-[11px] text-emerald-300">
                      {Math.round(fd.current_weight * 100)}% → {Math.round(fd.next_weight * 100)}%
                    </span>
                  </div>
                  <p className="mt-1 text-[11px] text-slate-400">
                    적중률 {fd.directional_hit_rate_pct.toFixed(0)}% · 정합도{" "}
                    {fd.alignment_score >= 0 ? "+" : ""}
                    {fd.alignment_score.toFixed(2)} (표본 {fd.sample_count})
                  </p>
                  <p className="mt-1 text-[11px] text-slate-300">{fd.diagnosis}</p>
                </div>
              ))}
            </div>
          )}

          <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
            <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-3 text-xs">
              <p className="mb-1.5 font-semibold text-slate-200">예상과 달랐던 핵심 원인</p>
              <ul className="space-y-1 text-[11px] text-slate-300">
                {report.latest_post_mortem.root_causes.map((cause) => (
                  <li key={cause}>• {cause}</li>
                ))}
              </ul>
            </div>
            <div className="rounded-lg border border-emerald-500/20 bg-emerald-500/5 p-3 text-xs">
              <p className="mb-1.5 font-semibold text-emerald-300">내일 투자 자동 반영</p>
              <ul className="space-y-1 text-[11px] text-slate-200">
                {report.latest_post_mortem.tomorrow_reflections.map((ref) => (
                  <li key={ref}>• {ref}</li>
                ))}
              </ul>
            </div>
          </div>
        </section>
      ) : (
        <section
          aria-label="전략 사후 평가 대기 안내"
          className="rounded-xl border border-slate-800 bg-slate-900/70 p-4 text-xs"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3 className="text-sm font-semibold text-slate-100">
              오늘 전략 사후 평가 &amp; 내일 투자 반영 (예측 vs 실제)
            </h3>
            <span className="rounded-full border border-slate-700 bg-slate-950 px-2.5 py-0.5 text-[11px] text-slate-300">
              15:45 KST 장 마감 후 자동 채점 예정
            </span>
          </div>
          <p className="mt-1.5 text-slate-400">
            장 마감(15:45 KST) 리포트 실행 시 오늘 8종목 장전 전략·체결 결과를 실제 종가와 대조하여 예측 적중/오판 원인을 분석하고, 내일 팩터 가중치·매수 문턱·경계 종목 감점을 자동 반영합니다.
          </p>
        </section>
      )}

      <div className="grid grid-cols-1 gap-5 lg:grid-cols-2">
        <section className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
          <div className="mb-3 flex items-center justify-between">
            <div className="flex items-center gap-2">
              <TrendingUp className="h-4 w-4 text-emerald-400" aria-hidden="true" />
              <h3 className="text-sm font-semibold text-slate-100">
                오늘의 투자 전략: {strategy.strategy_label}
              </h3>
            </div>
            <span className="rounded border border-slate-700 bg-slate-950 px-2 py-0.5 text-[11px] text-slate-300">
              {strategy.strategy}
            </span>
          </div>

          <div className="mb-3 space-y-1.5">
            <div className="flex justify-between text-[11px] text-slate-400">
              <span>
                의사결정 가중치 (뉴스·수급·매크로{" "}
                {Math.round(
                  (strategy.news_weight + strategy.flow_weight + strategy.global_weight) * 100
                )}
                % + 단기추세 {Math.round(strategy.price_weight * 100)}%)
              </span>
            </div>
            <div className="flex h-3 w-full overflow-hidden rounded-full bg-slate-800">
              <div
                style={{ width: `${Math.round(strategy.news_weight * 100)}%` }}
                className="bg-emerald-500"
                title={`종목별 최신 뉴스 ${Math.round(strategy.news_weight * 100)}%`}
              />
              <div
                style={{ width: `${Math.round(strategy.flow_weight * 100)}%` }}
                className="bg-sky-500"
                title={`외국인·기관 수급 ${Math.round(strategy.flow_weight * 100)}%`}
              />
              <div
                style={{ width: `${Math.round(strategy.global_weight * 100)}%` }}
                className="bg-indigo-500"
                title={`글로벌 매크로 ${Math.round(strategy.global_weight * 100)}%`}
              />
              <div
                style={{ width: `${Math.round(strategy.price_weight * 100)}%` }}
                className="bg-amber-500"
                title={`단기 20일 추세 ${Math.round(strategy.price_weight * 100)}%`}
              />
            </div>
            <div className="flex flex-wrap gap-3 text-[11px] text-slate-300">
              <span className="inline-flex items-center gap-1">
                <span className="h-2 w-2 rounded-full bg-emerald-500" />
                종목뉴스 {Math.round(strategy.news_weight * 100)}%
              </span>
              <span className="inline-flex items-center gap-1">
                <span className="h-2 w-2 rounded-full bg-sky-500" />
                키움수급 {Math.round(strategy.flow_weight * 100)}%
              </span>
              <span className="inline-flex items-center gap-1">
                <span className="h-2 w-2 rounded-full bg-indigo-500" />
                글로벌매크로 {Math.round(strategy.global_weight * 100)}%
              </span>
              <span className="inline-flex items-center gap-1">
                <span className="h-2 w-2 rounded-full bg-amber-500" />
                최근20일추세 {Math.round(strategy.price_weight * 100)}%
              </span>
            </div>
          </div>

          <div className="grid grid-cols-2 gap-2 text-xs sm:grid-cols-4">
            <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-2">
              <p className="text-[10px] text-slate-400">뉴스 매수 문턱</p>
              <p className="font-semibold text-slate-100">+{strategy.news_buy_threshold.toFixed(2)}</p>
            </div>
            <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-2">
              <p className="text-[10px] text-slate-400">단기 학습 구간</p>
              <p className="font-semibold text-slate-100">{strategy.learning_window_days}거래일</p>
            </div>
            <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-2">
              <p className="text-[10px] text-slate-400">ATR 손절/트레일</p>
              <p className="font-semibold text-slate-100">
                {strategy.stop_loss_atr_mult}x / {strategy.trailing_stop_atr_mult}x
              </p>
            </div>
            <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-2">
              <p className="text-[10px] text-slate-400">변동성 타겟</p>
              <p className="font-semibold text-slate-100">{strategy.target_volatility_pct}%</p>
            </div>
          </div>
        </section>

        <section className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
          <div className="mb-3 flex items-center justify-between">
            <h3 className="text-sm font-semibold text-slate-100">일일 검증 &amp; 자율 개선 결정</h3>
            {latestTuning && (
              <span
                className={`rounded-full border px-2.5 py-0.5 text-[11px] font-bold ${tuningBadgeStyle(
                  latestTuning.action
                )}`}
              >
                {latestTuning.action}
              </span>
            )}
          </div>
          {latestTuning ? (
            <div className="space-y-2 text-xs">
              <p className="text-slate-200">{latestTuning.reason}</p>
              <p className="text-[11px] text-slate-400">
                전략 상태: `{latestTuning.previous_strategy}` → `{latestTuning.new_strategy}` (일자{" "}
                {latestTuning.date})
              </p>
              {Object.keys(latestTuning.changes).length > 0 ? (
                <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-2.5">
                  <p className="mb-1 text-[11px] font-semibold text-slate-300">파라미터 조정 내역</p>
                  <ul className="space-y-0.5 text-[11px] text-slate-300">
                    {Object.entries(latestTuning.changes).map(([k, diff]) => (
                      <li key={k}>
                        • {k}: {String(diff.from)} → {String(diff.to)}
                      </li>
                    ))}
                  </ul>
                </div>
              ) : (
                <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-2.5 text-[11px] text-slate-400">
                  파라미터 변경 없음 (현재 매크로·뉴스 가드 및 방어 수치 유지)
                </div>
              )}
            </div>
          ) : (
            <p className="text-xs text-slate-400">장 마감 리뷰 실행 시 튜닝 판단이 기록됩니다.</p>
          )}
        </section>
      </div>

      {/* Holdings & Today's Trade Actions */}
      <div className="grid grid-cols-1 gap-5 lg:grid-cols-12">
        <section className="rounded-xl border border-slate-800 bg-slate-900/70 p-4 lg:col-span-6">
          <h3 className="mb-3 text-sm font-semibold text-slate-100">실제 모의계좌 보유 종목</h3>
          {account.positions.length === 0 ? (
            <p className="rounded-lg border border-slate-800 bg-slate-950/60 p-4 text-center text-xs text-slate-400">
              현재 보유 중인 종목이 없습니다 (전액 예수금 방어 대기).
            </p>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead>
                  <tr className="border-b border-slate-800 text-[11px] text-slate-400">
                    <th className="py-2">종목</th>
                    <th className="py-2 text-right">수량</th>
                    <th className="py-2 text-right">평균단가</th>
                    <th className="py-2 text-right">현재가</th>
                    <th className="py-2 text-right">평가손익</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800/70">
                  {account.positions.map((pos) => (
                    <tr key={pos.symbol}>
                      <td className="py-2 font-medium text-slate-100">
                        {pos.name} <span className="text-slate-500">({pos.symbol})</span>
                      </td>
                      <td className="py-2 text-right text-slate-200">{pos.quantity}주</td>
                      <td className="py-2 text-right text-slate-300">{formatKRW(pos.avg_price)}</td>
                      <td className="py-2 text-right text-slate-100">{formatKRW(pos.current_price)}</td>
                      <td className={`py-2 text-right font-semibold ${krxColorClass(pos.unrealized_pnl)}`}>
                        {formatSignedKRW(pos.unrealized_pnl)} ({formatSignedPct(pos.return_pct)})
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>

        <section className="rounded-xl border border-slate-800 bg-slate-900/70 p-4 lg:col-span-6">
          <h3 className="mb-3 text-sm font-semibold text-slate-100">당일 매수·매도 및 방어 로그</h3>
          {report.today_actions.length === 0 ? (
            <p className="rounded-lg border border-slate-800 bg-slate-950/60 p-4 text-center text-xs text-slate-400">
              당일 체결 또는 매매 대기 기록이 없습니다. 아래 8종목 실시간 판단표를 참고하세요.
            </p>
          ) : (
            <div className="max-h-64 space-y-1.5 overflow-y-auto text-xs">
              {report.today_actions.map((log, idx) => {
                const badge = actionBadgeStyle(log.action);
                return (
                  <div
                    key={`${log.symbol}-${log.action}-${idx}`}
                    className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-slate-950/70 px-3 py-2"
                  >
                    <div className="flex items-center gap-2">
                      <span className={`rounded border px-1.5 py-0.5 text-[10px] font-bold ${badge.cls}`}>
                        {badge.label}
                      </span>
                      <span className="font-medium text-slate-100">
                        {log.symbol_name} ({log.symbol})
                      </span>
                      {log.quantity > 0 && (
                        <span className="text-slate-300">
                          {log.quantity}주 @ {formatKRW(log.price)}
                        </span>
                      )}
                    </div>
                    <span className="text-[11px] text-slate-400">{log.detail}</span>
                  </div>
                );
              })}
            </div>
          )}
        </section>
      </div>

      {/* 8-Stock News + Kiwoom ka10059 Flow + Signal Table */}
      <section className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 className="text-sm font-semibold text-slate-100">
              KOSPI 8종목 최신 뉴스 · 키움 외국인/기관 수급(`ka10059`) · 종합 판단
            </h3>
            <p className="text-xs text-slate-400">
              매크로 국면 `{intel.regime}` (종합 {intel.combined_score >= 0 ? "+" : ""}
              {intel.combined_score.toFixed(2)}, 매수 비중 {Math.round(intel.buy_size_multiplier * 100)}%)
              {intel.risk_off_reasons.length > 0 ? ` · ${intel.risk_off_reasons.join(", ")}` : ""}
            </p>
          </div>
        </div>

        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead>
              <tr className="border-b border-slate-800 text-[11px] text-slate-400">
                <th className="py-2 pr-3">종목</th>
                <th className="py-2 pr-3 text-right">키움 현재가</th>
                <th className="py-2 pr-3">종목 뉴스 감성</th>
                <th className="py-2 pr-3">외인·기관 3일 수급</th>
                <th className="py-2 pr-3 text-right">종합 점수</th>
                <th className="py-2 pr-3">판단</th>
                <th className="py-2">핵심 헤드라인</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/70">
              {report.symbol_evaluations.map((ev) => {
                const nBadge = newsBiasBadge(ev.symbol_news_bias, ev.symbol_news_score);
                const aBadge = actionBadgeStyle(ev.action);
                return (
                  <tr key={ev.symbol} className="hover:bg-slate-950/50">
                    <td className="py-2 pr-3 font-medium text-slate-100 whitespace-nowrap">
                      {ev.name} <span className="text-slate-500">({ev.symbol})</span>
                    </td>
                    <td className="py-2 pr-3 text-right font-semibold text-slate-100 whitespace-nowrap">
                      {formatKRW(ev.price)}
                    </td>
                    <td className="py-2 pr-3 whitespace-nowrap">
                      <span className={`rounded px-1.5 py-0.5 text-[10px] font-semibold ${nBadge.cls}`}>
                        {nBadge.label}
                      </span>
                    </td>
                    <td className="py-2 pr-3 text-[11px] text-slate-300">
                      {ev.flow_summary || "수급 데이터 없음"}
                    </td>
                    <td className={`py-2 pr-3 text-right font-bold whitespace-nowrap ${krxColorClass(ev.composite_score)}`}>
                      {ev.composite_score >= 0 ? "+" : ""}
                      {ev.composite_score.toFixed(2)}
                    </td>
                    <td className="py-2 pr-3 whitespace-nowrap">
                      <span className={`rounded border px-1.5 py-0.5 text-[10px] font-bold ${aBadge.cls}`}>
                        {aBadge.label}
                      </span>
                    </td>
                    <td className="max-w-xs truncate py-2 text-[11px] text-slate-400" title={ev.top_headline}>
                      {ev.top_headline || ev.detail}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </section>

      {/* 30-Day History + Collapsible Markdown */}
      <section className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <h3 className="text-sm font-semibold text-slate-100">30일 누적 기록 &amp; 보고서 원문</h3>
          {report.report_markdown && (
            <button
              type="button"
              onClick={() => setMarkdownOpen((prev) => !prev)}
              className="inline-flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-800 px-3 py-1 text-xs font-medium text-slate-200 hover:bg-slate-700"
            >
              {markdownOpen ? (
                <>
                  <ChevronUp className="h-3.5 w-3.5" aria-hidden="true" /> 원문 접기
                </>
              ) : (
                <>
                  <ChevronDown className="h-3.5 w-3.5" aria-hidden="true" /> 일일 보고서 원문 보기 (장전 1차 · 장후 2차 자동 갱신)
                </>
              )}
            </button>
          )}
        </div>

        <EquityProgressChart snapshot={report} />

        {report.daily_snapshots.length > 0 && (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead>
                <tr className="border-b border-slate-800 text-[11px] text-slate-400">
                  <th className="py-1.5">날짜</th>
                  <th className="py-1.5 text-right">Day</th>
                  <th className="py-1.5">전략</th>
                  <th className="py-1.5 text-right">총 평가자산</th>
                  <th className="py-1.5 text-right">일간</th>
                  <th className="py-1.5 text-right">누적</th>
                  <th className="py-1.5 text-right">B&amp;H 대비 Alpha</th>
                  <th className="py-1.5 text-right">MDD</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/70">
                {[...report.daily_snapshots].reverse().map((row) => (
                  <tr key={row.date}>
                    <td className="py-1.5 text-slate-200">{row.date}</td>
                    <td className="py-1.5 text-right text-slate-400">{row.day_number}/30</td>
                    <td className="py-1.5 text-slate-300">{row.strategy}</td>
                    <td className="py-1.5 text-right text-slate-100">{formatKRW(row.total_equity)}</td>
                    <td className={`py-1.5 text-right ${krxColorClass(row.daily_return_pct)}`}>
                      {formatSignedPct(row.daily_return_pct)}
                    </td>
                    <td className={`py-1.5 text-right font-semibold ${krxColorClass(row.cumulative_return_pct)}`}>
                      {formatSignedPct(row.cumulative_return_pct)}
                    </td>
                    <td className={`py-1.5 text-right ${krxColorClass(row.alpha_pct)}`}>
                      {row.alpha_pct >= 0 ? "+" : ""}
                      {row.alpha_pct.toFixed(2)}%p
                    </td>
                    <td className="py-1.5 text-right text-amber-300">-{row.mdd_pct.toFixed(2)}%</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}

        {markdownOpen && report.report_markdown && (
          <pre className="mt-3 max-h-96 overflow-auto whitespace-pre-wrap rounded-lg border border-slate-800 bg-slate-950 p-3 text-xs leading-relaxed text-slate-300">
            {report.report_markdown}
          </pre>
        )}
      </section>
    </div>
  );
}
