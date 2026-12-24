"use client";

import { AlertTriangle, Globe2, Newspaper, ShieldAlert } from "lucide-react";

import { formatSignedPct, krxColorClass } from "@/lib/format";
import type { GlobalIntelSnapshot } from "@/lib/types";

interface GlobalIntelCardProps {
  intel: GlobalIntelSnapshot | null;
  onSelectSymbol?: (symbol: string) => void;
}

const REGIME_STYLES: Record<
  GlobalIntelSnapshot["regime"],
  { label: string; badgeCls: string }
> = {
  RISK_ON: {
    label: "RISK_ON (우호적)",
    badgeCls: "border-emerald-500/40 bg-emerald-500/15 text-emerald-300",
  },
  NEUTRAL: {
    label: "NEUTRAL (중립)",
    badgeCls: "border-slate-600 bg-slate-800 text-slate-200",
  },
  CAUTION: {
    label: "CAUTION (경계)",
    badgeCls: "border-amber-500/40 bg-amber-500/15 text-amber-200",
  },
  RISK_OFF: {
    label: "RISK_OFF (매수 중단)",
    badgeCls: "border-red-500/40 bg-red-500/15 text-red-300",
  },
};

function multiplierLabel(mult: number): string {
  if (mult <= 0) return "신규 매수 차단";
  return `매수 비중 ${Math.round(mult * 100)}%`;
}

function sentimentBadge(score: number): { text: string; cls: string } {
  if (score >= 0.25) return { text: "호재", cls: "bg-red-500/15 text-red-300" };
  if (score <= -0.25) return { text: "악재", cls: "bg-blue-500/15 text-blue-300" };
  return { text: "중립", cls: "bg-slate-800 text-slate-400" };
}

export function GlobalIntelCard({ intel, onSelectSymbol }: GlobalIntelCardProps) {
  if (!intel) {
    return (
      <section className="rounded-xl border border-slate-800 bg-slate-900/70 p-4 text-xs text-slate-400">
        글로벌 매크로 및 해외 뉴스 데이터를 불러오는 중입니다...
      </section>
    );
  }

  const regimeMeta = REGIME_STYLES[intel.regime];
  const symbolNewsItems = Object.values(intel.symbol_news ?? {}).filter(
    (item) => item.headline_count > 0
  );

  return (
    <section
      aria-label="글로벌 매크로 최신 뉴스 감성"
      className="rounded-xl border border-slate-800 bg-slate-900/70 p-4"
    >
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <Globe2 className="h-4 w-4 text-indigo-400" aria-hidden="true" />
          <h2 className="text-sm font-semibold text-slate-100">
            글로벌 매크로 · 최신 뉴스 감성 (뉴스 주도 엔진)
          </h2>
        </div>
        <div className="flex flex-wrap items-center gap-2 text-[11px]">
          <span className={`rounded-full border px-2.5 py-0.5 font-bold ${regimeMeta.badgeCls}`}>
            {regimeMeta.label}
          </span>
          <span className="rounded-full border border-slate-700 bg-slate-950 px-2.5 py-0.5 font-semibold text-slate-200">
            {multiplierLabel(intel.buy_size_multiplier)}
          </span>
          {intel.tighten_stops && (
            <span className="inline-flex items-center gap-1 rounded-full border border-amber-500/40 bg-amber-500/15 px-2.5 py-0.5 font-semibold text-amber-200">
              <ShieldAlert className="h-3 w-3" aria-hidden="true" />
              ATR 손절 강화
            </span>
          )}
        </div>
      </div>

      {intel.macro_indicators.length > 0 && (
        <div className="mb-3 grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-4">
          {intel.macro_indicators.map((m) => (
            <div
              key={m.symbol}
              className="rounded-lg border border-slate-800/80 bg-slate-950/60 px-2.5 py-2"
            >
              <p className="text-[11px] text-slate-400">{m.name}</p>
              <div className="mt-0.5 flex items-baseline justify-between gap-1">
                <span className="text-xs font-bold text-slate-100">
                  {m.price.toLocaleString("en-US", { maximumFractionDigits: 2 })}
                </span>
                <span className={`text-[11px] font-semibold ${krxColorClass(m.change_1d_pct)}`}>
                  {formatSignedPct(m.change_1d_pct)}
                </span>
              </div>
            </div>
          ))}
        </div>
      )}

      {intel.risk_off_reasons.length > 0 && (
        <div className="mb-3 flex flex-wrap items-center gap-1.5">
          {intel.risk_off_reasons.map((reason) => (
            <span
              key={reason}
              className="inline-flex items-center gap-1 rounded-md border border-amber-500/30 bg-amber-500/10 px-2 py-0.5 text-[11px] text-amber-200"
            >
              <AlertTriangle className="h-3 w-3 shrink-0" aria-hidden="true" />
              {reason}
            </span>
          ))}
        </div>
      )}

      {symbolNewsItems.length > 0 && (
        <div className="mb-3 border-t border-slate-800/80 pt-2.5">
          <p className="mb-1.5 text-[11px] font-medium text-slate-400">
            종목별 최신 뉴스 감성 (한국어 + 외신 · 클릭 시 차트 전환)
          </p>
          <div className="flex flex-wrap gap-1.5">
            {symbolNewsItems.map((item) => {
              const badge = sentimentBadge(item.sentiment_score);
              const scoreText = `${item.sentiment_score >= 0 ? "+" : ""}${item.sentiment_score.toFixed(2)}`;
              return (
                <button
                  key={item.symbol}
                  type="button"
                  title={item.top_headline || item.name}
                  onClick={() => onSelectSymbol?.(item.symbol)}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-slate-800 bg-slate-950/70 px-2 py-1 text-[11px] text-slate-200 transition hover:border-slate-600 hover:bg-slate-900"
                >
                  <span className="font-semibold">{item.name}</span>
                  <span className={`rounded px-1.5 py-0.5 text-[10px] font-bold ${badge.cls}`}>
                    {badge.text} {scoreText}
                  </span>
                </button>
              );
            })}
          </div>
        </div>
      )}

      {intel.headlines.length > 0 && (
        <div className="space-y-1.5 border-t border-slate-800/80 pt-2.5">
          <div className="flex items-center gap-1.5 text-[11px] font-medium text-slate-400">
            <Newspaper className="h-3.5 w-3.5" aria-hidden="true" />
            <span>주요 해외 뉴스 헤드라인 (종합 감성 {intel.news_score >= 0 ? "+" : ""}{intel.news_score.toFixed(2)})</span>
          </div>
          <ul className="space-y-1 text-xs">
            {intel.headlines.slice(0, 4).map((item) => {
              const badge = sentimentBadge(item.sentiment_score);
              return (
                <li
                  key={item.title}
                  className="flex items-center justify-between gap-2 rounded bg-slate-950/50 px-2.5 py-1.5"
                >
                  <span className="truncate text-slate-200" title={item.title}>
                    {item.title}
                  </span>
                  <div className="flex shrink-0 items-center gap-1.5">
                    <span className="text-[10px] text-slate-500">{item.source}</span>
                    <span className={`rounded px-1.5 py-0.5 text-[10px] font-semibold ${badge.cls}`}>
                      {badge.text}
                    </span>
                  </div>
                </li>
              );
            })}
          </ul>
        </div>
      )}
    </section>
  );
}
