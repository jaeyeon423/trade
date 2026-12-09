"use client";

import { Wallet } from "lucide-react";

import { formatKRW, formatSignedKRW, formatSignedPct, krxColorClass } from "@/lib/format";
import type { AccountSummary } from "@/lib/types";

interface AccountOverviewProps {
  account: AccountSummary | null;
  onSelectSymbol: (symbol: string) => void;
}

export function AccountOverview({ account, onSelectSymbol }: AccountOverviewProps) {
  if (!account) {
    return (
      <section
        role="status"
        aria-live="polite"
        className="rounded-xl border border-slate-800 bg-slate-900/60 p-4"
      >
        <p className="text-sm text-slate-400">계좌 정보를 불러오는 중입니다...</p>
      </section>
    );
  }

  return (
    <section className="space-y-4">
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
          <div className="flex items-center justify-between text-xs text-slate-400">
            <span>총 평가자산</span>
            <Wallet className="h-4 w-4 text-slate-500" aria-hidden="true" />
          </div>
          <p className="mt-1.5 text-lg font-bold text-slate-100">
            {formatKRW(account.total_equity)}
          </p>
          <p className="mt-0.5 text-[11px] text-slate-500">계좌 {account.account_no}</p>
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
          <p className="text-xs text-slate-400">주문 가능 예수금</p>
          <p className="mt-1.5 text-lg font-bold text-slate-100">
            {formatKRW(account.cash)}
          </p>
          <p className="mt-0.5 text-[11px] text-slate-500">가용 현금</p>
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
          <p className="text-xs text-slate-400">일간 손익</p>
          <p className={`mt-1.5 text-lg font-bold ${krxColorClass(account.daily_pnl)}`}>
            {formatSignedKRW(account.daily_pnl)}
          </p>
          <p className={`mt-0.5 text-[11px] ${krxColorClass(account.daily_pnl_pct)}`}>
            {formatSignedPct(account.daily_pnl_pct)}
          </p>
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
          <p className="text-xs text-slate-400">보유 평가손익</p>
          <p className={`mt-1.5 text-lg font-bold ${krxColorClass(account.unrealized_pnl)}`}>
            {formatSignedKRW(account.unrealized_pnl)}
          </p>
          <p className="mt-0.5 text-[11px] text-slate-500">
            보유 종목 {account.positions.length}개
          </p>
        </div>
      </div>

      <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
        <h2 className="mb-3 text-sm font-semibold text-slate-200">보유 종목 잔고</h2>
        {account.positions.length === 0 ? (
          <p className="text-xs text-slate-500">
            현재 보유 중인 종목이 없습니다. 우측 주문 패널 또는 자동매매로 포지션을 생성하세요.
          </p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-slate-800 text-slate-400">
                <tr>
                  <th scope="col" className="py-2 pr-3">종목</th>
                  <th scope="col" className="py-2 pr-3 text-right">수량</th>
                  <th scope="col" className="py-2 pr-3 text-right">매입단가</th>
                  <th scope="col" className="py-2 pr-3 text-right">현재가</th>
                  <th scope="col" className="py-2 pr-3 text-right">평가금액</th>
                  <th scope="col" className="py-2 text-right">평가손익 (수익률)</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/70">
                {account.positions.map((pos) => (
                  <tr
                    key={pos.symbol}
                    className="transition hover:bg-slate-800/40"
                  >
                    <td className="py-2 pr-3 font-medium text-slate-100">
                      <button
                        type="button"
                        onClick={() => onSelectSymbol(pos.symbol)}
                        className="text-left hover:text-emerald-300 hover:underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-emerald-400"
                      >
                        {pos.name} <span className="text-slate-500">({pos.symbol})</span>
                      </button>
                    </td>
                    <td className="py-2 pr-3 text-right text-slate-200">
                      {pos.quantity.toLocaleString("ko-KR")}주
                    </td>
                    <td className="py-2 pr-3 text-right text-slate-300">
                      {formatKRW(pos.avg_price)}
                    </td>
                    <td className="py-2 pr-3 text-right text-slate-200">
                      {formatKRW(pos.current_price)}
                    </td>
                    <td className="py-2 pr-3 text-right text-slate-200">
                      {formatKRW(pos.market_value)}
                    </td>
                    <td className={`py-2 text-right font-semibold ${krxColorClass(pos.unrealized_pnl)}`}>
                      {formatSignedKRW(pos.unrealized_pnl)} ({formatSignedPct(pos.return_pct)})
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </section>
  );
}
