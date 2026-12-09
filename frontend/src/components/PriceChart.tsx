"use client";

import { useState } from "react";

import { formatKRW } from "@/lib/format";
import type { Candle } from "@/lib/types";

interface PriceChartProps {
  symbol: string;
  symbolName: string;
  candles: Candle[];
}

export function PriceChart({ symbol, symbolName, candles }: PriceChartProps) {
  const [hoveredIndex, setHoveredIndex] = useState<number | null>(null);

  if (candles.length === 0) {
    return (
      <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-6 text-center text-sm text-slate-400">
        차트 데이터를 불러오는 중입니다...
      </div>
    );
  }

  const width = 760;
  const height = 320;
  const padLeft = 16;
  const padRight = 68;
  const padTop = 18;
  const padBottom = 34;
  const chartW = width - padLeft - padRight;
  const chartH = height - padTop - padBottom;

  const prices = candles.flatMap((c) => {
    const vals = [c.high, c.low];
    if (c.sma20 !== null) vals.push(c.sma20);
    if (c.sma60 !== null) vals.push(c.sma60);
    return vals;
  });
  const minPrice = Math.min(...prices);
  const maxPrice = Math.max(...prices);
  const span = Math.max(maxPrice - minPrice, 1);

  const xFor = (idx: number) =>
    padLeft + ((idx + 0.5) / candles.length) * chartW;
  const yFor = (price: number) =>
    padTop + ((maxPrice - price) / span) * chartH;

  const candleWidth = Math.max(2, Math.min(10, (chartW / candles.length) * 0.65));

  const buildPath = (selector: (c: Candle) => number | null) => {
    const pts: string[] = [];
    candles.forEach((c, idx) => {
      const val = selector(c);
      if (val === null) return;
      const cmd = pts.length === 0 ? "M" : "L";
      pts.push(`${cmd} ${xFor(idx).toFixed(1)} ${yFor(val).toFixed(1)}`);
    });
    return pts.join(" ");
  };

  const sma20Path = buildPath((c) => c.sma20);
  const sma60Path = buildPath((c) => c.sma60);

  const activeCandle =
    hoveredIndex !== null && candles[hoveredIndex]
      ? candles[hoveredIndex]
      : candles[candles.length - 1];

  const yTicks = [0, 0.25, 0.5, 0.75, 1].map((ratio) => {
    const price = maxPrice - ratio * span;
    return { y: padTop + ratio * chartH, label: Math.round(price).toLocaleString("ko-KR") };
  });

  return (
    <section className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="text-sm font-semibold text-slate-100">
            {symbolName} ({symbol}) 일봉 차트
          </h2>
          <p className="text-xs text-slate-400">
            {activeCandle.date} · 시 {formatKRW(activeCandle.open)} · 고{" "}
            {formatKRW(activeCandle.high)} · 저 {formatKRW(activeCandle.low)} · 종{" "}
            <span className="font-semibold text-slate-100">
              {formatKRW(activeCandle.close)}
            </span>
          </p>
        </div>

        <div className="flex items-center gap-3 text-[11px]">
          <span className="inline-flex items-center gap-1 text-amber-300">
            <span className="h-0.5 w-3 bg-amber-400" /> SMA 20
          </span>
          <span className="inline-flex items-center gap-1 text-violet-300">
            <span className="h-0.5 w-3 bg-violet-400" /> SMA 60
          </span>
          {activeCandle.rsi14 !== null && (
            <span className="rounded bg-slate-800 px-2 py-0.5 text-slate-300">
              RSI(14): {activeCandle.rsi14.toFixed(1)}
            </span>
          )}
        </div>
      </div>

      <svg
        data-testid="candlestick-chart"
        viewBox={`0 0 ${width} ${height}`}
        className="w-full overflow-visible select-none"
        role="img"
        aria-label={`${symbolName} 일봉 캔들 차트`}
      >
        {yTicks.map((tick) => (
          <g key={tick.label}>
            <line
              x1={padLeft}
              x2={width - padRight}
              y1={tick.y}
              y2={tick.y}
              stroke="#1e293b"
              strokeDasharray="3 3"
            />
            <text
              x={width - padRight + 6}
              y={tick.y + 4}
              fill="#94a3b8"
              fontSize="10"
            >
              {tick.label}
            </text>
          </g>
        ))}

        {candles.map((c, idx) => {
          const x = xFor(idx);
          const isUp = c.close >= c.open;
          const color = isUp ? "#ef4444" : "#3b82f6";
          const bodyTop = yFor(Math.max(c.open, c.close));
          const bodyBottom = yFor(Math.min(c.open, c.close));
          const bodyH = Math.max(1.5, bodyBottom - bodyTop);
          return (
            <g
              key={c.date}
              onMouseEnter={() => setHoveredIndex(idx)}
              onMouseLeave={() => setHoveredIndex(null)}
            >
              <line
                x1={x}
                x2={x}
                y1={yFor(c.high)}
                y2={yFor(c.low)}
                stroke={color}
                strokeWidth="1.2"
              />
              <rect
                x={x - candleWidth / 2}
                y={bodyTop}
                width={candleWidth}
                height={bodyH}
                fill={color}
                rx="0.5"
              />
            </g>
          );
        })}

        {sma20Path && (
          <path
            data-testid="sma20-line"
            d={sma20Path}
            fill="none"
            stroke="#fbbf24"
            strokeWidth="1.5"
          />
        )}
        {sma60Path && (
          <path
            data-testid="sma60-line"
            d={sma60Path}
            fill="none"
            stroke="#a78bfa"
            strokeWidth="1.5"
          />
        )}
      </svg>
    </section>
  );
}
