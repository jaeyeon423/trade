"use client";

import { Activity, AlertOctagon, Bot, ShieldCheck, TrendingUp } from "lucide-react";

interface StatusHeaderProps {
  brokerMode: string;
  kiwoomEnv: string;
  wsConnected: boolean;
  killSwitchActive: boolean;
  botRunning: boolean;
  activeTab: "terminal" | "backtest";
  onSelectTab: (tab: "terminal" | "backtest") => void;
  onToggleKillSwitch: () => void;
  onToggleBot: () => void;
}

export function StatusHeader({
  brokerMode,
  kiwoomEnv,
  wsConnected,
  killSwitchActive,
  botRunning,
  activeTab,
  onSelectTab,
  onToggleKillSwitch,
  onToggleBot,
}: StatusHeaderProps) {
  const isLive = brokerMode === "kiwoom" && kiwoomEnv === "live";

  return (
    <header className="border-b border-slate-800 bg-slate-950/90 backdrop-blur">
      <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-4 px-4 py-3">
        <div className="flex items-center gap-3">
          <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-emerald-500/15 text-emerald-400">
            <TrendingUp className="h-5 w-5" />
          </div>
          <div>
            <div className="flex items-center gap-2">
              <h1 className="text-base font-semibold tracking-tight text-slate-100">
                Kiwoom Quant Desk
              </h1>
              <span
                className={`rounded px-2 py-0.5 text-[11px] font-semibold uppercase ${
                  isLive
                    ? "bg-red-500/20 text-red-300 border border-red-500/40"
                    : "bg-emerald-500/15 text-emerald-300 border border-emerald-500/30"
                }`}
              >
                {brokerMode.toUpperCase()} · KIWOOM {kiwoomEnv.toUpperCase()}
              </span>
            </div>
            <div className="mt-0.5 flex items-center gap-3 text-xs text-slate-400">
              <span className="inline-flex items-center gap-1.5">
                <span
                  className={`h-2 w-2 rounded-full ${
                    wsConnected ? "bg-emerald-400" : "bg-amber-400"
                  }`}
                />
                {wsConnected ? "실시간 WebSocket 연결됨" : "REST 폴링 모드"}
              </span>
              <span className="inline-flex items-center gap-1">
                <ShieldCheck className="h-3.5 w-3.5 text-slate-400" />
                5 RPS 제한 & 리스크 가드 활성
              </span>
            </div>
          </div>
        </div>

        <nav className="flex items-center gap-2" aria-label="대시보드 메뉴">
          <button
            type="button"
            onClick={() => onSelectTab("terminal")}
            className={`rounded-lg px-3 py-1.5 text-sm font-medium transition ${
              activeTab === "terminal"
                ? "bg-slate-800 text-white"
                : "text-slate-400 hover:bg-slate-900 hover:text-slate-200"
            }`}
          >
            <Activity className="mr-1.5 inline h-4 w-4" />
            실시간 트레이딩
          </button>
          <button
            type="button"
            onClick={() => onSelectTab("backtest")}
            className={`rounded-lg px-3 py-1.5 text-sm font-medium transition ${
              activeTab === "backtest"
                ? "bg-slate-800 text-white"
                : "text-slate-400 hover:bg-slate-900 hover:text-slate-200"
            }`}
          >
            백테스팅 연구실
          </button>
        </nav>

        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={onToggleBot}
            disabled={killSwitchActive && !botRunning}
            className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-semibold transition ${
              botRunning
                ? "bg-amber-500/20 text-amber-300 border border-amber-500/40 hover:bg-amber-500/30"
                : "bg-sky-500/20 text-sky-300 border border-sky-500/40 hover:bg-sky-500/30 disabled:opacity-40"
            }`}
          >
            <Bot className="h-4 w-4" />
            {botRunning ? "자동매매 중지" : "자동매매 시작"}
          </button>

          <button
            type="button"
            onClick={onToggleKillSwitch}
            className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-bold transition ${
              killSwitchActive
                ? "bg-red-600 text-white shadow-lg shadow-red-900/40 hover:bg-red-500"
                : "border border-red-500/50 bg-red-500/15 text-red-300 hover:bg-red-500/25"
            }`}
          >
            <AlertOctagon className="h-4 w-4" />
            {killSwitchActive ? "킬스위치 해제" : "긴급 킬스위치"}
          </button>
        </div>
      </div>
    </header>
  );
}
