import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { AccountOverview } from "@/components/AccountOverview";
import { BacktestPanel } from "@/components/BacktestPanel";
import { DailyReportDashboard } from "@/components/DailyReportDashboard";
import { GlobalIntelCard } from "@/components/GlobalIntelCard";
import { OrderPanel } from "@/components/OrderPanel";
import { PriceChart } from "@/components/PriceChart";
import { StatusHeader } from "@/components/StatusHeader";
import { formatKRW, formatSignedPct, isValidKrxSymbol } from "@/lib/format";
import type {
  AccountSummary,
  BacktestResult,
  Candle,
  GlobalIntelSnapshot,
  PublishedReportSnapshot,
  StrategyCompareResult,
  SymbolInfo,
  WalkForwardResult,
} from "@/lib/types";

const SAMPLE_SYMBOLS: SymbolInfo[] = [
  {
    symbol: "005930",
    name: "삼성전자",
    market: "KOSPI",
    quote: {
      symbol: "005930",
      name: "삼성전자",
      price: 72500,
      change: 1200,
      change_pct: 1.68,
      volume: 1245000,
      timestamp: "2026-12-09T09:00:00Z",
    },
  },
  {
    symbol: "000660",
    name: "SK하이닉스",
    market: "KOSPI",
    quote: {
      symbol: "000660",
      name: "SK하이닉스",
      price: 192000,
      change: -1500,
      change_pct: -0.78,
      volume: 850000,
      timestamp: "2026-12-09T09:00:00Z",
    },
  },
];

const SAMPLE_CANDLES: Candle[] = [
  {
    date: "2026-12-05",
    open: 70000,
    high: 71500,
    low: 69500,
    close: 71000,
    volume: 1000000,
    sma20: 70200,
    sma60: 69000,
    rsi14: 54.2,
  },
  {
    date: "2026-12-08",
    open: 71000,
    high: 72200,
    low: 70800,
    close: 71800,
    volume: 1100000,
    sma20: 70400,
    sma60: 69100,
    rsi14: 58.1,
  },
  {
    date: "2026-12-09",
    open: 71800,
    high: 73000,
    low: 71500,
    close: 72500,
    volume: 1245000,
    sma20: 70700,
    sma60: 69250,
    rsi14: 61.5,
  },
];

describe("Format utilities", () => {
  it("formats KRW, signed percentages, handles NaN, and validates 6-digit KRX codes", () => {
    expect(formatKRW(50000000)).toBe("50,000,000원");
    expect(formatKRW(Number.NaN)).toBe("-");
    expect(formatSignedPct(1.68)).toBe("+1.68%");
    expect(formatSignedPct(-0.78)).toBe("-0.78%");
    expect(isValidKrxSymbol("005930")).toBe(true);
    expect(isValidKrxSymbol("5930")).toBe(false);
    expect(isValidKrxSymbol("AAPL")).toBe(false);
  });
});

describe("AccountOverview", () => {
  it("renders holdings and selects symbol via keyboard-accessible button", () => {
    const onSelectSymbol = vi.fn();
    const account: AccountSummary = {
      account_no: "PAPER-KRX-01",
      cash: 40_000_000,
      total_equity: 47_250_000,
      daily_start_equity: 47_000_000,
      daily_pnl: 250_000,
      daily_pnl_pct: 0.53,
      unrealized_pnl: 250_000,
      positions: [
        {
          symbol: "005930",
          name: "삼성전자",
          quantity: 100,
          avg_price: 70_000,
          current_price: 72_500,
          market_value: 7_250_000,
          unrealized_pnl: 250_000,
          return_pct: 3.57,
        },
      ],
    };

    render(<AccountOverview account={account} onSelectSymbol={onSelectSymbol} />);
    const symbolBtn = screen.getByRole("button", { name: /삼성전자/i });
    fireEvent.click(symbolBtn);
    expect(onSelectSymbol).toHaveBeenCalledWith("005930");
  });
});

describe("StatusHeader", () => {
  it("renders mode badge, bot status, and triggers Kill-Switch callback", () => {
    const onToggleKillSwitch = vi.fn();
    render(
      <StatusHeader
        brokerMode="paper"
        kiwoomEnv="mock"
        wsConnected={true}
        killSwitchActive={false}
        botRunning={true}
        activeTab="terminal"
        onSelectTab={vi.fn()}
        onToggleKillSwitch={onToggleKillSwitch}
        onToggleBot={vi.fn()}
      />
    );

    expect(screen.getByText(/PAPER/i)).toBeInTheDocument();
    expect(screen.getByText(/KIWOOM MOCK/i)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /킬스위치|Kill-Switch/i }));
    expect(onToggleKillSwitch).toHaveBeenCalledTimes(1);
  });
});

describe("OrderPanel", () => {
  it("validates 6-digit KRX symbol and submits valid limit buy order", async () => {
    const onSubmitOrder = vi.fn().mockResolvedValue(undefined);
    render(
      <OrderPanel
        symbols={SAMPLE_SYMBOLS}
        selectedSymbol="005930"
        onSelectSymbol={vi.fn()}
        orders={[]}
        killSwitchActive={false}
        errorMessage="테스트 리스크 경고"
        onSubmitOrder={onSubmitOrder}
        onCancelOrder={vi.fn()}
      />
    );

    expect(screen.getByText("테스트 리스크 경고")).toBeInTheDocument();

    const symbolInput = screen.getByLabelText("종목코드");
    fireEvent.change(symbolInput, { target: { value: "123" } });
    fireEvent.click(screen.getByRole("button", { name: /주문 전송/i }));

    expect(screen.getByText(/6자리 숫자/i)).toBeInTheDocument();
    expect(onSubmitOrder).not.toHaveBeenCalled();

    fireEvent.change(symbolInput, { target: { value: "005930" } });
    fireEvent.change(screen.getByLabelText("주문수량"), { target: { value: "10" } });
    fireEvent.change(screen.getByLabelText("주문단가"), { target: { value: "72500" } });
    fireEvent.click(screen.getByRole("button", { name: /주문 전송/i }));

    await waitFor(() => {
      expect(onSubmitOrder).toHaveBeenCalledWith({
        symbol: "005930",
        side: "BUY",
        order_type: "LIMIT",
        quantity: 10,
        price: 72500,
      });
    });
  });
});

describe("PriceChart", () => {
  it("renders SVG candlestick chart and SMA20/SMA60 paths", () => {
    render(<PriceChart symbol="005930" symbolName="삼성전자" candles={SAMPLE_CANDLES} />);
    const svg = screen.getByTestId("candlestick-chart");
    expect(svg).toBeInTheDocument();
    expect(screen.getByTestId("sma20-line")).toBeInTheDocument();
    expect(screen.getByTestId("sma60-line")).toBeInTheDocument();
  });
});

describe("BacktestPanel", () => {
  it("runs backtest and displays KPI metrics and trade log", async () => {
    const mockResult: BacktestResult = {
      symbol: "005930",
      strategy: "sma_crossover",
      initial_capital: 10000000,
      final_equity: 11250000,
      total_return_pct: 12.5,
      cagr_pct: 18.4,
      max_drawdown_pct: 4.2,
      sharpe_ratio: 1.45,
      win_rate_pct: 66.7,
      total_trades: 3,
      equity_curve: [
        { date: "2026-10-01", equity: 10000000, drawdown_pct: 0 },
        { date: "2026-12-09", equity: 11250000, drawdown_pct: 0 },
      ],
      trades: [
        {
          entry_date: "2026-10-10",
          exit_date: "2026-11-05",
          entry_price: 70000,
          exit_price: 75000,
          quantity: 100,
          pnl: 420000,
          return_pct: 6.0,
        },
      ],
    };

    const onRunBacktest = vi.fn().mockResolvedValue(mockResult);
    render(
      <BacktestPanel
        symbols={SAMPLE_SYMBOLS}
        defaultSymbol="005930"
        result={mockResult}
        loading={false}
        onRunBacktest={onRunBacktest}
      />
    );

    expect(screen.getByText("총 수익률")).toBeInTheDocument();
    expect(screen.getByText("최대 낙폭 (MDD)")).toBeInTheDocument();
    expect(screen.getByText("샤프 지수")).toBeInTheDocument();
    expect(screen.getByText("승률")).toBeInTheDocument();
    expect(screen.getByText("+12.50%")).toBeInTheDocument();
    expect(screen.getByText("2026-10-10")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /백테스트 실행/i }));
    await waitFor(() => {
      expect(onRunBacktest).toHaveBeenCalledTimes(1);
    });
  });

  it("renders Walk-Forward overfitting verdict and 4-strategy comparison apply action", async () => {
    const mockWf: WalkForwardResult = {
      symbol: "005930",
      strategy: "volatility_breakout",
      n_splits: 3,
      avg_in_sample_sharpe: 1.4,
      avg_out_of_sample_sharpe: 0.95,
      combined_oos_return_pct: 11.2,
      combined_oos_benchmark_pct: 4.5,
      combined_oos_excess_pct: 6.7,
      worst_oos_mdd_pct: 5.4,
      total_oos_trades: 9,
      overfit_risk: "LOW",
      verdict_summary: "표본 외(OOS) 검증 통과",
      folds: [
        {
          fold: 1,
          train_start: "2026-01-01",
          train_end: "2026-06-01",
          test_start: "2026-06-02",
          test_end: "2026-08-01",
          selected_params: { breakout_k: 0.5 },
          in_sample_return_pct: 10.2,
          in_sample_sharpe: 1.4,
          out_of_sample_return_pct: 4.1,
          out_of_sample_benchmark_pct: 1.5,
          out_of_sample_sharpe: 0.95,
          out_of_sample_mdd_pct: 3.2,
          out_of_sample_trades: 3,
        },
      ],
    };
    const mockCompare: StrategyCompareResult = {
      symbol: "005930",
      days: 240,
      benchmark_return_pct: 4.5,
      recommended_strategy: "volatility_breakout",
      entries: [
        {
          strategy: "volatility_breakout",
          label: "변동성 돌파 + 노이즈 필터",
          total_return_pct: 14.2,
          benchmark_return_pct: 4.5,
          excess_return_pct: 9.7,
          cagr_pct: 15.0,
          max_drawdown_pct: 4.1,
          sharpe_ratio: 1.55,
          calmar_ratio: 3.65,
          profit_factor: 2.3,
          win_rate_pct: 62.5,
          expectancy_pct: 1.8,
          total_trades: 8,
          stopped_out_trades: 1,
          score: 1.81,
        },
      ],
    };

    const onRunWalkForward = vi.fn().mockResolvedValue(mockWf);
    const onCompareStrategies = vi.fn().mockResolvedValue(mockCompare);
    const onApplyStrategy = vi.fn();

    render(
      <BacktestPanel
        symbols={SAMPLE_SYMBOLS}
        defaultSymbol="005930"
        result={null}
        walkForwardResult={mockWf}
        compareResult={mockCompare}
        loading={false}
        onRunBacktest={vi.fn()}
        onRunWalkForward={onRunWalkForward}
        onCompareStrategies={onCompareStrategies}
        onApplyStrategy={onApplyStrategy}
      />
    );

    expect(screen.getByText(/과최적화 위험 낮음 \(LOW\)/i)).toBeInTheDocument();
    expect(screen.getByText(/표본 외\(OOS\) 검증 통과/i)).toBeInTheDocument();
    expect(screen.getByText("변동성 돌파 + 노이즈 필터")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Walk-Forward 검증/i }));
    await waitFor(() => {
      expect(onRunWalkForward).toHaveBeenCalledTimes(1);
    });

    fireEvent.click(screen.getByRole("button", { name: /4개 전략 비교/i }));
    await waitFor(() => {
      expect(onCompareStrategies).toHaveBeenCalledTimes(1);
    });

    fireEvent.click(screen.getByRole("button", { name: /봇에 적용/i }));
    expect(onApplyStrategy).toHaveBeenCalledWith({
      strategy: "volatility_breakout",
      use_regime_filter: true,
      stop_loss_atr_mult: 2,
      trailing_stop_atr_mult: 2.5,
      target_volatility_pct: 15,
    });
  });

  it("renders GlobalIntelCard with regime, macro indicators, warnings, and headlines", () => {
    const mockIntel: GlobalIntelSnapshot = {
      fetched_at: "2026-12-10T00:00:00Z",
      macro_indicators: [
        { symbol: "^IXIC", name: "NASDAQ", price: 24063.38, change_1d_pct: -2.53, change_5d_pct: -1.8 },
        { symbol: "^SOX", name: "SOX 반도체", price: 9228.15, change_1d_pct: -4.14, change_5d_pct: -3.1 },
      ],
      headlines: [
        {
          title: "Fed Signals Rate Hike as Tariff Fears Hit Chip Stocks",
          source: "Reuters",
          published_at: "Thu, 10 Dec 2026 00:00:00 GMT",
          link: "",
          category: "macro",
          sentiment_score: -0.75,
          matched_keywords: ["rate hike", "tariff"],
        },
      ],
      macro_score: -0.65,
      news_score: -0.75,
      sector_scores: { semiconductor: -0.75 },
      symbol_news: {
        "000660": {
          symbol: "000660",
          name: "SK하이닉스",
          sentiment_score: -0.65,
          headline_count: 4,
          bias: "BEARISH",
          top_headline: "SK하이닉스 자사주 매입 종료 임박·수출규제 우려",
          top_source: "한국경제",
          catalysts: ["수출규제", "자사주 매입 종료"],
        },
        "005380": {
          symbol: "005380",
          name: "현대차",
          sentiment_score: 0.45,
          headline_count: 3,
          bias: "BULLISH",
          top_headline: "현대차 북미 판매 호조 상승",
          top_source: "매일경제",
          catalysts: ["상승"],
        },
      },
      combined_score: -0.7,
      regime: "RISK_OFF",
      buy_size_multiplier: 0.0,
      tighten_stops: true,
      risk_off_reasons: ["NASDAQ 1일 -2.53% 급락", "SOX 반도체 1일 -4.14% 약세"],
      degraded: false,
    };

    const onSelectSymbol = vi.fn();
    render(<GlobalIntelCard intel={mockIntel} onSelectSymbol={onSelectSymbol} />);
    expect(screen.getByText(/RISK_OFF \(매수 중단\)/i)).toBeInTheDocument();
    expect(screen.getByText("신규 매수 차단")).toBeInTheDocument();
    expect(screen.getByText("ATR 손절 강화")).toBeInTheDocument();
    expect(screen.getByText("NASDAQ")).toBeInTheDocument();
    expect(screen.getByText("SOX 반도체")).toBeInTheDocument();
    expect(screen.getByText(/Fed Signals Rate Hike/i)).toBeInTheDocument();
    expect(screen.getByText("SK하이닉스")).toBeInTheDocument();
    expect(screen.getByText("현대차")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /SK하이닉스/i }));
    expect(onSelectSymbol).toHaveBeenCalledWith("000660");
  });

  it("renders DailyReportDashboard with mocked account, evaluations, date switcher, and markdown", () => {
    const sampleReport: PublishedReportSnapshot = {
      available: true,
      source: "vercel_blob",
      experiment_id: "mock-30d",
      published_at: "2026-12-10T06:45:00Z",
      report_date: "2026-12-10",
      day_number: 1,
      total_days: 30,
      start_date: "2026-12-10",
      end_date: "2027-01-09",
      last_session_type: "premarket",
      report_phase: "premarket",
      premarket_plan: {
        date: "2026-12-10",
        generated_at: "2026-12-09T23:30:00Z",
        market_stance: "SELECTIVE_BUY",
        stance_label: "경계 속 선별 매수",
        headline_summary: "매크로 CAUTION 국면에서 매수 후보 1종목(셀트리온) 선별",
        key_macro_drivers: ["VIX 변동성 경계(20.7)"],
        buy_candidates: [
          {
            symbol: "068270",
            name: "셀트리온",
            current_price: 222000,
            category: "BUY_CANDIDATE",
            composite_score: 0.27,
            news_score: 0.16,
            flow_score: 0.8,
            atr_stop_price: 211000,
            rationale: "외국인·기관 동반 순매수 + 단기 강세",
            top_headline: "셀트리온 순매수 유입",
          },
        ],
        watch_list: [],
        avoid_or_sell_list: [
          {
            symbol: "000660",
            name: "SK하이닉스",
            current_price: 1229000,
            category: "AVOID_OR_SELL",
            composite_score: -0.29,
            news_score: -0.03,
            flow_score: -0.8,
            atr_stop_price: 1080000,
            rationale: "외인·기관 동반 순매도",
            top_headline: "수출규제 경계",
          },
        ],
        execution_rules: ["KIWOOM_ENV=mock · LIVE_TRADING_ENABLED=false"],
      },
      account: {
        account_label: "키움 모의투자 (KIWOOM_ENV=mock)",
        total_equity: 100_000_000,
        cash: 100_000_000,
        invested_value: 0,
        unrealized_pnl: 0,
        daily_return_pct: 0.0,
        cumulative_return_pct: 0.0,
        benchmark_cum_return_pct: 0.0,
        alpha_pct: 0.0,
        mdd_pct: 0.0,
        positions: [],
      },
      strategy: {
        strategy: "news_catalyst",
        strategy_label: "최신 뉴스·수급 주도형",
        learning_window_days: 60,
        news_buy_threshold: 0.22,
        news_sell_threshold: -0.22,
        news_weight: 0.4,
        flow_weight: 0.25,
        global_weight: 0.2,
        price_weight: 0.15,
        stop_loss_atr_mult: 2.0,
        trailing_stop_atr_mult: 2.5,
        target_volatility_pct: 15.0,
        use_regime_filter: true,
        use_global_intel: true,
        use_investor_flow: true,
      },
      global_intel: {
        fetched_at: "2026-12-10T06:45:00Z",
        macro_indicators: [],
        headlines: [],
        macro_score: 0.12,
        news_score: -0.39,
        sector_scores: { semiconductor: -0.4 },
        combined_score: -0.11,
        regime: "CAUTION",
        buy_size_multiplier: 0.5,
        tighten_stops: true,
        risk_off_reasons: ["VIX 변동성 경계(20.7)"],
        degraded: false,
      },
      symbol_evaluations: [
        {
          symbol: "000660",
          name: "SK하이닉스",
          price: 1_229_000,
          action: "SELL_WATCH",
          signal: -1,
          composite_score: -0.28,
          symbol_news_score: 0.03,
          symbol_news_bias: "NEUTRAL",
          top_headline: "노무라 목표가 철회 및 수출규제 경계",
          flow_score: -0.8,
          flow_summary: "외국인 3일 -1,510,067 / 기관 3일 -858,566 (동반 순매도)",
          detail: "종합 -0.28",
        },
      ],
      today_actions: [],
      recent_orders: [],
      daily_snapshots: [
        {
          date: "2026-12-10",
          day_number: 1,
          strategy: "news_catalyst",
          total_equity: 100_000_000,
          cash: 100_000_000,
          unrealized_pnl: 0,
          daily_return_pct: 0.0,
          cumulative_return_pct: 0.0,
          benchmark_cum_return_pct: 0.0,
          alpha_pct: 0.0,
          mdd_pct: 0.0,
          open_positions_count: 0,
          trades_today: 0,
        },
      ],
      tuning_history: [
        {
          date: "2026-12-10",
          action: "KEEP",
          previous_strategy: "news_catalyst",
          new_strategy: "news_catalyst",
          changes: {},
          reason: "최신 뉴스·수급 주도형 유지",
          evidence_oos_sharpe: -0.5,
          evidence_overfit_risk: "MODERATE",
        },
      ],
      available_dates: ["2026-12-10"],
      report_markdown: "# 일일 보고서 원문 테스트",
    };

    const onSelectDate = vi.fn();
    render(
      <DailyReportDashboard
        report={sampleReport}
        loading={false}
        selectedDate="2026-12-10"
        onSelectDate={onSelectDate}
        onRefresh={vi.fn()}
      />
    );

    expect(screen.getAllByText("100,000,000원").length).toBeGreaterThanOrEqual(2);
    expect(screen.getByText(/Vercel Private Blob 동기화/i)).toBeInTheDocument();
    expect(screen.getByText("장 시작 전 전략 브리핑")).toBeInTheDocument();
    expect(screen.getByText("경계 속 선별 매수")).toBeInTheDocument();
    expect(screen.getByText(/손절 예상 211,000원/)).toBeInTheDocument();
    expect(screen.getByText("1,229,000원")).toBeInTheDocument();
    expect(screen.getAllByText(/동반 순매도/).length).toBeGreaterThanOrEqual(2);

    fireEvent.click(screen.getByRole("button", { name: /일일 보고서 원문 보기/i }));
    expect(screen.getByText("# 일일 보고서 원문 테스트")).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText("보고서 날짜 선택"), {
      target: { value: "2026-12-10" },
    });
    expect(onSelectDate).toHaveBeenCalledWith("2026-12-10");
    expect(screen.getByText(/15:45 KST 장 마감 후 자동 채점 예정/)).toBeInTheDocument();
  });

  it("renders carried_over_lessons and latest_post_mortem scorecard when present", () => {
    const reportWithPostMortem: PublishedReportSnapshot = {
      available: true,
      source: "vercel_blob",
      experiment_id: "mock-30d",
      published_at: "2026-12-11T00:00:00Z",
      report_date: "2026-12-11",
      day_number: 2,
      total_days: 30,
      start_date: "2026-12-10",
      end_date: "2027-01-09",
      last_session_type: "premarket",
      report_phase: "premarket",
      premarket_plan: {
        date: "2026-12-11",
        generated_at: "2026-12-10T23:30:00Z",
        market_stance: "SELECTIVE_BUY",
        stance_label: "경계 속 선별 매수",
        headline_summary: "전일 복기 교훈을 반영한 2일차 전략",
        key_macro_drivers: [],
        buy_candidates: [],
        watch_list: [],
        avoid_or_sell_list: [],
        execution_rules: [],
        carried_over_lessons: ["셀트리온(068270) 1일 경계 감점(-0.06) 부여 — 익일 재진입 기준 강화"],
        previous_review_grade: "2026-12-10 등급 B (적중률 68.8%)",
      },
      latest_post_mortem: {
        date: "2026-12-10",
        day_number: 1,
        overall_grade: "B",
        verdict_summary: "등급 B (방향 적중률 68.8% · 선별 스프레드 +1.40%p · 오판 1건 / 기회손실 1건)",
        hit_rate_pct: 68.8,
        buy_candidates_avg_return_pct: 1.1,
        avoid_list_avg_return_pct: -0.3,
        universe_avg_return_pct: 0.4,
        selection_spread_pct: 1.4,
        executed_buys_avg_return_pct: 1.1,
        stock_reviews: [
          {
            symbol: "005380",
            name: "현대차",
            planned_category: "BUY_CANDIDATE",
            executed_action: "ORDER_BUY",
            planned_price: 282_000,
            entry_price: 282_000,
            close_price: 289_000,
            intraday_return_pct: 2.48,
            trade_return_pct: 2.48,
            verdict: "HIT",
            verdict_label: "예측 적중",
            expected_composite: 0.23,
            news_score: 0.2,
            flow_score: 0.35,
            global_score: 0.03,
            price_score: 0.37,
            mismatch_cause: "선별 매수 적중 — 종합 +0.23 신호 이후 +2.48% 마감",
          },
          {
            symbol: "068270",
            name: "셀트리온",
            planned_category: "BUY_CANDIDATE",
            executed_action: "ORDER_BUY",
            planned_price: 219_500,
            entry_price: 219_500,
            close_price: 215_000,
            intraday_return_pct: -2.05,
            trade_return_pct: -2.05,
            verdict: "MISS_LOSS",
            verdict_label: "오판 (매수 후 하락)",
            expected_composite: 0.25,
            news_score: 0.11,
            flow_score: 0.8,
            global_score: -0.08,
            price_score: 0.14,
            mismatch_cause: "장중 수급 이탈 — 장전 수급(+0.80) 대비 마감 수급 약화",
          },
        ],
        factor_diagnostics: [
          {
            factor: "news",
            label: "종목 뉴스",
            current_weight: 0.4,
            next_weight: 0.42,
            directional_hit_rate_pct: 75.0,
            alignment_score: 0.14,
            sample_count: 6,
            diagnosis: "예측 방향 일치 → 비중 확대 (0.40→0.42)",
          },
        ],
        root_causes: ["[셀트리온] 오판 (매수 후 하락): 장중 수급 이탈"],
        tomorrow_reflections: ["팩터 가중치 자동 보정: 종목 뉴스 40%→42%"],
        parameter_updates: { news_weight: { from: 0.4, to: 0.42 } },
      },
      account: {
        account_label: "하이브리드 모의계좌",
        total_equity: 100_000_000,
        cash: 94_513_177,
        invested_value: 5_486_000,
        unrealized_pnl: 0,
        daily_return_pct: 0,
        cumulative_return_pct: 0,
        benchmark_cum_return_pct: 0,
        alpha_pct: 0,
        mdd_pct: 0,
        positions: [],
      },
      strategy: {
        strategy: "news_catalyst",
        strategy_label: "최신 뉴스·수급 주도형",
        learning_window_days: 60,
        news_buy_threshold: 0.22,
        news_sell_threshold: -0.22,
        news_weight: 0.42,
        flow_weight: 0.23,
        global_weight: 0.2,
        price_weight: 0.15,
        stop_loss_atr_mult: 2.0,
        trailing_stop_atr_mult: 2.5,
        target_volatility_pct: 15.0,
        use_regime_filter: true,
        use_global_intel: true,
        use_investor_flow: true,
      },
      global_intel: {
        fetched_at: "2026-12-11T00:00:00Z",
        macro_indicators: [],
        headlines: [],
        macro_score: 0.1,
        news_score: 0.1,
        sector_scores: {},
        combined_score: 0.1,
        regime: "NEUTRAL",
        buy_size_multiplier: 1.0,
        tighten_stops: false,
        risk_off_reasons: [],
        degraded: false,
      },
      symbol_evaluations: [],
      today_actions: [],
      recent_orders: [],
      daily_snapshots: [],
      tuning_history: [],
      available_dates: ["2026-12-11"],
      report_markdown: "",
    };

    render(
      <DailyReportDashboard
        report={reportWithPostMortem}
        loading={false}
        selectedDate="2026-12-11"
        onSelectDate={vi.fn()}
        onRefresh={vi.fn()}
      />
    );

    expect(screen.getByText("전일 복기 반영 교훈")).toBeInTheDocument();
    expect(screen.getByText("2026-12-10 등급 B (적중률 68.8%)")).toBeInTheDocument();
    expect(screen.getByText("등급 B")).toBeInTheDocument();
    expect(screen.getByText("+1.40%p")).toBeInTheDocument();
    expect(screen.getAllByText(/장중 수급 이탈/).length).toBeGreaterThanOrEqual(2);
    expect(screen.getByText("40% → 42%")).toBeInTheDocument();
    expect(screen.getByText(/팩터 가중치 자동 보정: 종목 뉴스 40%→42%/)).toBeInTheDocument();
  });

  it("renders 5-arm 500M arena leaderboard and switches selected arm details", () => {
    const arenaReport: PublishedReportSnapshot = {
      available: true,
      source: "vercel_blob",
      experiment_id: "mock-30d",
      published_at: "2026-12-12T09:00:00Z",
      report_date: "2026-12-12",
      day_number: 1,
      total_days: 30,
      start_date: "2026-12-12",
      end_date: "2027-01-11",
      last_session_type: "review",
      report_phase: "postmarket_review",
      account: {
        account_label: "5전략 아레나 통합 (5억 원 · 5전략)",
        total_equity: 502_500_000,
        cash: 380_000_000,
        invested_value: 122_500_000,
        unrealized_pnl: 2_500_000,
        daily_return_pct: 0.5,
        cumulative_return_pct: 0.5,
        benchmark_cum_return_pct: -0.2,
        alpha_pct: 0.7,
        mdd_pct: 0.1,
        positions: [],
      },
      strategy: {
        strategy: "news_catalyst",
        strategy_label: "5전략 아레나 (대표: 최신 뉴스·수급 주도형)",
        learning_window_days: 60,
        news_buy_threshold: 0.2,
        news_sell_threshold: -0.2,
        news_weight: 0.4,
        flow_weight: 0.25,
        global_weight: 0.2,
        price_weight: 0.15,
        stop_loss_atr_mult: 2.0,
        trailing_stop_atr_mult: 2.5,
        target_volatility_pct: 45,
        use_regime_filter: true,
        use_global_intel: true,
        use_investor_flow: true,
      },
      global_intel: {
        fetched_at: "2026-12-12T09:00:00Z",
        macro_indicators: [],
        headlines: [],
        macro_score: 0.1,
        news_score: 0.1,
        sector_scores: {},
        combined_score: 0.1,
        regime: "NEUTRAL",
        buy_size_multiplier: 1.0,
        tighten_stops: false,
        risk_off_reasons: [],
        degraded: false,
      },
      symbol_evaluations: [],
      today_actions: [],
      recent_orders: [],
      daily_snapshots: [],
      tuning_history: [],
      available_dates: ["2026-12-12"],
      report_markdown: "",
      arena: {
        arena_id: "mock-30d",
        total_initial_capital: 500_000_000,
        arm_count: 5,
        total_equity: 502_500_000,
        total_cash: 380_000_000,
        total_invested_value: 122_500_000,
        total_realized_pnl: 500_000,
        total_unrealized_pnl: 2_000_000,
        total_fees_paid: 25_000,
        combined_daily_return_pct: 0.5,
        combined_cumulative_return_pct: 0.5,
        benchmark_cum_return_pct: -0.2,
        combined_alpha_pct: 0.7,
        combined_mdd_pct: 0.1,
        leader_arm_id: "adaptive_news",
        leaderboard: [
          {
            rank: 1,
            arm_id: "adaptive_news",
            label: "균형 자율학습",
            description: "4팩터 균형 자율학습 설명",
            strategy: "news_catalyst",
            strategy_label: "최신 뉴스·수급 주도형",
            initial_capital: 100_000_000,
            total_equity: 101_500_000,
            cash: 75_000_000,
            invested_value: 26_500_000,
            realized_pnl: 0,
            unrealized_pnl: 1_500_000,
            total_fees_paid: 5_000,
            daily_return_pct: 1.5,
            cumulative_return_pct: 1.5,
            alpha_pct: 1.7,
            mdd_pct: 0.0,
            open_positions_count: 1,
            trades_today: 1,
            total_trades: 1,
            post_mortem_grade: "A",
            hit_rate_pct: 100,
            tuning_action: "KEEP",
            eod_flatten: false,
            auto_tune: true,
            params_summary: "뉴스 40 / 수급 25 / 매크로 20 / 추세 15%",
            positions: [],
            today_actions: [],
            daily_snapshots: [],
          },
          {
            rank: 2,
            arm_id: "intraday_flat",
            label: "당일청산 (무이월)",
            description: "15:05 KST 전량 청산 전략 설명",
            strategy: "news_catalyst",
            strategy_label: "최신 뉴스·수급 주도형",
            initial_capital: 100_000_000,
            total_equity: 100_500_000,
            cash: 100_500_000,
            invested_value: 0,
            realized_pnl: 500_000,
            unrealized_pnl: 0,
            total_fees_paid: 10_000,
            daily_return_pct: 0.5,
            cumulative_return_pct: 0.5,
            alpha_pct: 0.7,
            mdd_pct: 0.0,
            open_positions_count: 0,
            trades_today: 2,
            total_trades: 2,
            post_mortem_grade: "A",
            hit_rate_pct: 100,
            tuning_action: "KEEP",
            eod_flatten: true,
            auto_tune: false,
            params_summary: "15:05 청산",
            positions: [],
            today_actions: [
              {
                timestamp: "2026-12-12T06:05:00Z",
                date: "2026-12-12",
                symbol: "005930",
                symbol_name: "삼성전자",
                action: "EOD_FLATTEN",
                quantity: 100,
                price: 180_000,
                order_id: "HYB-FLAT",
                detail: "당일청산 완료",
              },
            ],
            daily_snapshots: [],
          },
          {
            rank: 3,
            arm_id: "defensive_flow",
            label: "방어 수급중시",
            description: "수급·매크로 방어형",
            strategy: "news_catalyst",
            strategy_label: "최신 뉴스·수급 주도형",
            initial_capital: 100_000_000,
            total_equity: 100_300_000,
            cash: 80_000_000,
            invested_value: 20_300_000,
            realized_pnl: 0,
            unrealized_pnl: 300_000,
            total_fees_paid: 3_000,
            daily_return_pct: 0.3,
            cumulative_return_pct: 0.3,
            alpha_pct: 0.5,
            mdd_pct: 0.1,
            open_positions_count: 1,
            trades_today: 1,
            total_trades: 1,
            post_mortem_grade: "B",
            hit_rate_pct: 75,
            tuning_action: "KEEP",
            eod_flatten: false,
            auto_tune: false,
            params_summary: "뉴스 25 / 수급 35 / 매크로 28 / 추세 12%",
            positions: [],
            today_actions: [],
            daily_snapshots: [],
          },
          {
            rank: 4,
            arm_id: "volatility_breakout",
            label: "변동성 돌파",
            description: "변동성 돌파 전략",
            strategy: "volatility_breakout",
            strategy_label: "변동성 돌파 + 노이즈 필터",
            initial_capital: 100_000_000,
            total_equity: 100_200_000,
            cash: 60_000_000,
            invested_value: 40_200_000,
            realized_pnl: 0,
            unrealized_pnl: 200_000,
            total_fees_paid: 4_000,
            daily_return_pct: 0.2,
            cumulative_return_pct: 0.2,
            alpha_pct: 0.4,
            mdd_pct: 0.2,
            open_positions_count: 1,
            trades_today: 1,
            total_trades: 1,
            post_mortem_grade: "B",
            hit_rate_pct: 70,
            tuning_action: "KEEP",
            eod_flatten: false,
            auto_tune: false,
            params_summary: "돌파 k=0.5",
            positions: [],
            today_actions: [],
            daily_snapshots: [],
          },
          {
            rank: 5,
            arm_id: "dual_momentum",
            label: "듀얼 모멘텀",
            description: "60일 듀얼 모멘텀",
            strategy: "dual_momentum",
            strategy_label: "듀얼 모멘텀 + 추세 필터",
            initial_capital: 100_000_000,
            total_equity: 100_000_000,
            cash: 100_000_000,
            invested_value: 0,
            realized_pnl: 0,
            unrealized_pnl: 0,
            total_fees_paid: 0,
            daily_return_pct: 0.0,
            cumulative_return_pct: 0.0,
            alpha_pct: 0.2,
            mdd_pct: 0.0,
            open_positions_count: 0,
            trades_today: 0,
            total_trades: 0,
            post_mortem_grade: "A",
            hit_rate_pct: 100,
            tuning_action: "KEEP",
            eod_flatten: false,
            auto_tune: false,
            params_summary: "모멘텀 60일",
            positions: [],
            today_actions: [],
            daily_snapshots: [],
          },
        ],
      },
    };

    render(
      <DailyReportDashboard
        report={arenaReport}
        loading={false}
        selectedDate="2026-12-12"
        onSelectDate={vi.fn()}
        onRefresh={vi.fn()}
      />
    );

    expect(screen.getByText(/총 시드 500,000,000원/)).toBeInTheDocument();
    expect(screen.getByText("균형 자율학습")).toBeInTheDocument();
    expect(screen.getByText("방어 수급중시")).toBeInTheDocument();
    expect(screen.getByText("당일청산 (무이월)")).toBeInTheDocument();
    expect(screen.getByText("변동성 돌파")).toBeInTheDocument();
    expect(screen.getByText("듀얼 모멘텀")).toBeInTheDocument();

    // Switch selected arm to intraday_flat and inspect its detail panel
    fireEvent.click(screen.getByRole("button", { name: /당일청산 \(무이월\)/ }));
    expect(screen.getByText(/선택 전략 상세: 당일청산 \(무이월\)/)).toBeInTheDocument();
    expect(screen.getByText("15:05 KST 전량 청산 전략 설명")).toBeInTheDocument();
    expect(screen.getByText("당일청산 완료")).toBeInTheDocument();
  });
});
