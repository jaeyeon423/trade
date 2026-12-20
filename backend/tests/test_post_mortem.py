from __future__ import annotations

from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from app.broker.paper_broker import PaperBroker
from app.config import Settings
from app.experiment.manager import MockExperimentManager
from app.experiment.models import (
    ExperimentConfig,
    PreMarketStockPlan,
    PreMarketStrategyPlan,
    SymbolEvaluationSummary,
    TradeActionLog,
)
from app.experiment.post_mortem import evaluate_daily_post_mortem
from app.experiment.report_store import ReportBlobStore
from app.market_intel.models import (
    GlobalIntelSnapshot,
    InvestorFlow,
    MacroIndicator,
    SymbolNewsSummary,
)
from app.market_intel.service import GlobalMarketIntelService
from app.models.schemas import Candle

KST = ZoneInfo("Asia/Seoul")


def _sample_candles(symbol: str, last_close: float) -> list[Candle]:
    return [
        Candle(
            date=f"2026-12-0{idx}" if idx < 10 else f"2026-12-{idx}",
            open=last_close,
            high=last_close * 1.01,
            low=last_close * 0.99,
            close=last_close,
            volume=150_000,
        )
        for idx in range(1, 10)
    ]


def test_post_mortem_diagnoses_hit_miss_loss_miss_opp_and_legacy_rationale() -> None:
    cfg = ExperimentConfig(
        start_date="2026-12-10",
        end_date="2027-01-09",
        symbols=["005930", "000660", "005380", "068270"],
        news_weight=0.40,
        flow_weight=0.25,
        global_weight=0.20,
        price_weight=0.15,
        news_buy_threshold=0.22,
    )
    premarket_plan = PreMarketStrategyPlan(
        date="2026-12-10",
        market_stance="SELECTIVE_BUY",
        stance_label="경계 속 선별 매수",
        headline_summary="테스트 브리핑",
        buy_candidates=[
            # Will HIT (+2.5%), all factors positive
            PreMarketStockPlan(
                symbol="005380",
                name="현대차",
                current_price=100_000.0,
                category="BUY_CANDIDATE",
                composite_score=0.35,
                news_score=0.40,
                flow_score=0.50,
                global_score=0.20,
                price_score=0.25,
                atr_stop_price=95_000.0,
                rationale="뉴스 +0.40 · 매크로 +0.20 · 단기20일 +0.25",
            ),
            # Will MISS_LOSS (-3.2%) -> triggers intraday flow reversal + 1-day penalty (-0.08)
            PreMarketStockPlan(
                symbol="068270",
                name="셀트리온",
                current_price=200_000.0,
                category="BUY_CANDIDATE",
                composite_score=0.28,
                news_score=0.30,
                flow_score=0.60,
                # Leave global_score/price_score at 0.0 to exercise legacy rationale parser!
                global_score=0.0,
                price_score=0.0,
                atr_stop_price=190_000.0,
                rationale=(
                    "뉴스 +0.30 | 종합 +0.28 "
                    "[종목뉴스 +0.30 · 수급 +0.60 · 매크로 -0.15 · 단기20일 +0.20]"
                ),
            ),
        ],
        watch_list=[
            PreMarketStockPlan(
                symbol="005930",
                name="삼성전자",
                current_price=180_000.0,
                category="WATCH",
                composite_score=0.05,
                news_score=0.0,
                flow_score=0.0,
                global_score=0.0,
                price_score=0.0,
                atr_stop_price=170_000.0,
                rationale="중립 관망",
            ),
        ],
        avoid_or_sell_list=[
            # Avoided due to lagged 3-day negative flow (-0.80), rallies +3.0% -> MISS_OPPORTUNITY
            PreMarketStockPlan(
                symbol="000660",
                name="SK하이닉스",
                current_price=1_000_000.0,
                category="AVOID_OR_SELL",
                composite_score=-0.30,
                news_score=-0.10,
                flow_score=-0.80,
                global_score=-0.20,
                price_score=-0.20,
                atr_stop_price=950_000.0,
                rationale="뉴스 -0.10 · 매크로 -0.20 · 단기20일 -0.20",
            ),
        ],
    )
    today_logs = [
        TradeActionLog(
            date="2026-12-10",
            symbol="005380",
            symbol_name="현대차",
            action="ORDER_BUY",
            quantity=10,
            price=100_000.0,
        ),
        TradeActionLog(
            date="2026-12-10",
            symbol="068270",
            symbol_name="셀트리온",
            action="ORDER_BUY",
            quantity=10,
            price=200_000.0,
        ),
    ]
    ref_prices = {
        "005380": 102_500.0,  # +2.5% HIT
        "068270": 193_600.0,  # -3.2% MISS_LOSS
        "005930": 180_900.0,  # +0.5% NEUTRAL
        "000660": 1_030_000.0,  # +3.0% MISS_OPPORTUNITY
    }
    frames = {
        sym: pd.DataFrame([c.model_dump() for c in _sample_candles(sym, px)])
        for sym, px in ref_prices.items()
    }
    flows_eod = {
        "068270": InvestorFlow(
            symbol="068270",
            date="2026-12-10",
            foreign_net_1d=-80_000,
            institution_net_1d=-30_000,
            foreign_net_3d=-10_000,
            institution_net_3d=-5_000,
            flow_score=-0.35,  # dropped by 0.95 vs morning +0.60
            summary="장중 외국인·기관 동반 이탈",
        )
    }
    intel_eod = GlobalIntelSnapshot(
        fetched_at="2026-12-10T06:45:00Z",
        regime="CAUTION",
        combined_score=0.02,
    )
    post_mortem, updates, penalties = evaluate_daily_post_mortem(
        today="2026-12-10",
        day_number=1,
        config=cfg,
        premarket_plan=premarket_plan,
        today_logs=today_logs,
        ref_prices=ref_prices,
        frames=frames,
        intel_eod=intel_eod,
        flows_eod=flows_eod,
        evaluations_eod=[
            SymbolEvaluationSummary(symbol=sym, name=sym, price=px, action="HOLD")
            for sym, px in ref_prices.items()
        ],
    )

    by_sym = {r.symbol: r for r in post_mortem.stock_reviews}
    assert by_sym["005380"].verdict == "HIT"
    assert by_sym["068270"].verdict == "MISS_LOSS"
    assert "장중 수급 이탈" in by_sym["068270"].mismatch_cause
    # Legacy rationale parsing populated global_score (-0.15) and price_score (+0.20)
    assert by_sym["068270"].global_score == pytest.approx(-0.15)
    assert by_sym["068270"].price_score == pytest.approx(0.20)
    assert by_sym["000660"].verdict == "MISS_OPPORTUNITY"
    assert "후행 3일 수급 왜곡" in by_sym["000660"].mismatch_cause
    assert by_sym["005930"].verdict == "NEUTRAL"

    # 1-day penalty assigned to 068270 (-3.2% <= -3.0% -> -0.08)
    assert penalties == {"068270": pytest.approx(-0.08)}

    # Factor weight sum stays exact 1.00 within bounds
    next_weights = {fd.factor: fd.next_weight for fd in post_mortem.factor_diagnostics}
    assert sum(next_weights.values()) == pytest.approx(1.00, abs=1e-6)
    assert 0.20 <= next_weights["news"] <= 0.55
    assert 0.10 <= next_weights["flow"] <= 0.40
    assert 0.10 <= next_weights["global"] <= 0.35
    assert 0.08 <= next_weights["price"] <= 0.30
    assert post_mortem.selection_spread_pct == pytest.approx(-3.35)
    assert any("068270" in ref for ref in post_mortem.tomorrow_reflections)
    assert updates is not None


def test_post_mortem_threshold_tightens_and_relaxes() -> None:
    cfg = ExperimentConfig(
        start_date="2026-12-10",
        end_date="2027-01-09",
        symbols=["005930", "000660", "005380", "068270"],
        news_buy_threshold=0.22,
        calibration_interval_days=1,
        calibration_window_days=1,
    )
    intel_ok = GlobalIntelSnapshot(fetched_at="2026-12-10T06:45:00Z", regime="NEUTRAL")
    # Case 1: MISS_LOSS & buy_avg < -0.5 -> threshold tightens +0.02 (0.24)
    plan_loss = PreMarketStrategyPlan(
        date="2026-12-10",
        market_stance="SELECTIVE_BUY",
        stance_label="테스트",
        headline_summary="테스트",
        buy_candidates=[
            PreMarketStockPlan(
                symbol="005380",
                name="현대차",
                current_price=100_000.0,
                category="BUY_CANDIDATE",
                composite_score=0.25,
                news_score=0.20,
                flow_score=0.20,
                global_score=0.05,
                price_score=0.05,
                atr_stop_price=95_000.0,
                rationale="테스트",
            )
        ],
        watch_list=[
            PreMarketStockPlan(
                symbol=sym,
                name=sym,
                current_price=100_000.0,
                category="WATCH",
                composite_score=0.0,
                news_score=0.0,
                flow_score=0.0,
                atr_stop_price=95_000.0,
                rationale="테스트",
            )
            for sym in ("005930", "000660", "068270")
        ],
    )
    _, updates_loss, _ = evaluate_daily_post_mortem(
        today="2026-12-10",
        day_number=1,
        config=cfg,
        premarket_plan=plan_loss,
        today_logs=[],
        ref_prices={
            "005380": 98_000.0,  # -2.0%
            "005930": 100_000.0,
            "000660": 100_000.0,
            "068270": 100_000.0,
        },
        frames={s: pd.DataFrame() for s in cfg.symbols},
        intel_eod=intel_ok,
        flows_eod={},
        evaluations_eod=[],
    )
    assert updates_loss["news_buy_threshold"] == {"from": 0.22, "to": 0.24}

    # Case 2: 2 MISS_OPPORTUNITY and 0 MISS_LOSS -> threshold relaxes -0.02 (0.20)
    plan_opp = PreMarketStrategyPlan(
        date="2026-12-10",
        market_stance="CAUTIOUS_WATCH",
        stance_label="테스트",
        headline_summary="테스트",
        avoid_or_sell_list=[
            PreMarketStockPlan(
                symbol=sym,
                name=sym,
                current_price=100_000.0,
                category="AVOID_OR_SELL",
                composite_score=0.18,
                news_score=0.10,
                flow_score=0.10,
                atr_stop_price=95_000.0,
                rationale="테스트",
            )
            for sym in ("005930", "000660")
        ],
        watch_list=[
            PreMarketStockPlan(
                symbol=sym,
                name=sym,
                current_price=100_000.0,
                category="WATCH",
                composite_score=0.0,
                news_score=0.0,
                flow_score=0.0,
                atr_stop_price=95_000.0,
                rationale="테스트",
            )
            for sym in ("005380", "068270")
        ],
    )
    _, updates_opp, _ = evaluate_daily_post_mortem(
        today="2026-12-10",
        day_number=1,
        config=cfg,
        premarket_plan=plan_opp,
        today_logs=[],
        ref_prices={
            "005930": 103_000.0,
            "000660": 102_500.0,
            "005380": 100_000.0,
            "068270": 100_000.0,
        },
        frames={s: pd.DataFrame() for s in cfg.symbols},
        intel_eod=intel_ok,
        flows_eod={},
        evaluations_eod=[],
    )
    assert updates_opp["news_buy_threshold"] == {"from": 0.22, "to": 0.20}


class _StubIntelService(GlobalMarketIntelService):
    def __init__(self, snapshot: GlobalIntelSnapshot) -> None:
        super().__init__(enabled=False)
        self._snap = snapshot

    async def get_snapshot(self, *, force_refresh: bool = False) -> GlobalIntelSnapshot:
        return self._snap


async def test_two_day_self_learning_loop_end_to_end(tmp_path: Path) -> None:
    broker = PaperBroker(initial_cash=100_000_000.0)
    # Seed positive buy candidate on 005380 and make 005380 drop on Day 1 close
    intel_snap = GlobalIntelSnapshot(
        fetched_at="2026-12-10T00:00:00Z",
        regime="NEUTRAL",
        combined_score=0.10,
        macro_indicators=[
            MacroIndicator(
                symbol="^GSPC", name="S&P 500", price=7000.0, change_1d_pct=0.2, change_5d_pct=0.5
            )
        ],
        symbol_news={
            "005380": SymbolNewsSummary(
                symbol="005380",
                name="현대차",
                sentiment_score=0.55,
                headline_count=3,
                bias="BULLISH",
                top_headline="현대차 신차 호조",
                top_source="매일경제",
                catalysts=["호조"],
            ),
            "000660": SymbolNewsSummary(
                symbol="000660",
                name="SK하이닉스",
                sentiment_score=-0.65,
                headline_count=3,
                bias="BEARISH",
                top_headline="SK하이닉스 수요 둔화 우려",
                top_source="뉴스핌",
                catalysts=["우려"],
            ),
        },
    )
    settings = Settings(
        broker_mode="paper",
        kiwoom_env="mock",
        live_trading_enabled=False,
        blob_read_write_token="",
        blob_store_id="",
        initial_paper_cash=100_000_000.0,
        max_single_order_krw=10_000_000.0,
        max_daily_loss_pct=3.0,
        max_position_weight_pct=40.0,
    )
    store = ReportBlobStore(settings, local_dir=tmp_path, cloud_enabled=False)
    mgr = MockExperimentManager(
        settings,
        base_dir=tmp_path,
        broker=broker,
        intel_service=_StubIntelService(intel_snap),
        report_store=store,
    )
    mgr.save_config(
        ExperimentConfig(
            start_date="2026-12-10",
            end_date="2027-01-09",
            symbols=["005930", "000660", "035420", "005380"],
            execution_mode="hybrid_local",
        )
    )

    # Day 1 08:30 premarket briefing
    day1_morning = datetime(2026, 12, 10, 8, 30, tzinfo=KST)
    await mgr.run_premarket_briefing(now_kst=day1_morning)

    # Simulate Day 1 close drop for buy candidate 005380 (-3.5%) & rally for avoided 000660 (+2.5%)
    for sym, mult in (("005380", 0.965), ("000660", 1.025)):
        prev_q = broker._quotes[sym]
        new_px = round(prev_q.price * mult, 0)
        broker._quotes[sym] = prev_q.model_copy(update={"price": new_px})
        broker._candles[sym][-1] = broker._candles[sym][-1].model_copy(update={"close": new_px})

    # Day 1 15:45 review -> grades, adjusts weights/threshold, stores cooldown penalty & lessons
    day1_evening = datetime(2026, 12, 10, 15, 45, tzinfo=KST)
    rev1 = await mgr.run_review_and_improve(now_kst=day1_evening)
    assert rev1["status"] == "REVIEWED"
    pm_dict = rev1["post_mortem"]
    assert pm_dict["date"] == "2026-12-10"
    assert len(pm_dict["tomorrow_reflections"]) >= 1

    state_after = mgr.load_state()
    assert len(state_after.post_mortems) == 1
    assert state_after.next_day_lessons == pm_dict["tomorrow_reflections"]
    assert "005380" in state_after.symbol_cooldown_penalties
    assert state_after.symbol_cooldown_penalties["005380"] == pytest.approx(-0.08)

    md_text = Path(rev1["report_path"]).read_text(encoding="utf-8")
    assert "오늘 전략 사후 평가 (장전 예측 vs 장마감 실제 결과)" in md_text
    assert "내일 투자 자동 반영" in md_text

    # Day 2 08:30 premarket carries over Day 1 lessons, grade, and 1-day penalty
    day2_morning = datetime(2026, 12, 11, 8, 30, tzinfo=KST)
    pre2 = await mgr.run_premarket_briefing(now_kst=day2_morning)
    plan2 = pre2["premarket_plan"]
    assert plan2["carried_over_lessons"] == pm_dict["tomorrow_reflections"]
    assert "2026-12-10 등급" in plan2["previous_review_grade"]

    snap2 = await store.load_snapshot("2026-12-11")
    assert snap2 is not None
    assert snap2.latest_post_mortem is not None
    assert snap2.latest_post_mortem.date == "2026-12-10"
    hyundai_eval = next(e for e in snap2.symbol_evaluations if e.symbol == "005380")
    assert "전일 오판 교정" in hyundai_eval.detail


def test_post_mortem_chase_trade_return_and_weight_shift() -> None:
    cfg = ExperimentConfig(
        start_date="2026-12-10",
        end_date="2027-01-09",
        symbols=["035420", "005380", "000660", "005930"],
        news_weight=0.40,
        flow_weight=0.25,
        global_weight=0.20,
        price_weight=0.15,
        news_buy_threshold=0.15,
        calibration_interval_days=1,
        calibration_window_days=1,
    )
    plan = PreMarketStrategyPlan(
        date="2026-12-10",
        market_stance="SELECTIVE_BUY",
        stance_label="테스트",
        headline_summary="테스트",
        watch_list=[
            # Morning price 163,700, chased at 167,600 (+2.38%), closed at 164,500 (-1.85% on entry)
            PreMarketStockPlan(
                symbol="035420",
                name="NAVER",
                current_price=163_700.0,
                category="WATCH",
                composite_score=0.10,
                news_score=0.17,
                flow_score=0.35,
                global_score=-0.12,
                price_score=-0.21,
                atr_stop_price=152_000.0,
                rationale="테스트",
            ),
            PreMarketStockPlan(
                symbol="005380",
                name="현대차",
                current_price=274_500.0,
                category="WATCH",
                composite_score=0.17,
                news_score=0.20,
                flow_score=0.35,
                global_score=-0.04,
                price_score=0.04,
                atr_stop_price=250_000.0,
                rationale="테스트",
            ),
        ],
        avoid_or_sell_list=[
            PreMarketStockPlan(
                symbol="000660",
                name="SK하이닉스",
                current_price=1_229_000.0,
                category="AVOID_OR_SELL",
                composite_score=-0.27,
                news_score=0.03,
                flow_score=-0.80,
                global_score=-0.20,
                price_score=0.28,
                atr_stop_price=1_073_000.0,
                rationale="테스트",
            ),
            PreMarketStockPlan(
                symbol="005930",
                name="삼성전자",
                current_price=182_400.0,
                category="AVOID_OR_SELL",
                composite_score=-0.26,
                news_score=0.23,
                flow_score=-0.80,
                global_score=-0.20,
                price_score=0.28,
                atr_stop_price=163_400.0,
                rationale="테스트",
            ),
        ],
    )
    logs = [
        TradeActionLog(
            date="2026-12-10",
            symbol="035420",
            symbol_name="NAVER",
            action="ORDER_BUY",
            quantity=134,
            price=167_600.0,
        )
    ]
    ref_prices = {
        "035420": 164_500.0,  # -1.85% from entry 167,600 (even though +0.49% from morning 163,700)
        "005380": 278_000.0,
        "000660": 1_268_000.0,  # +3.17% against flow -0.80
        "005930": 186_900.0,  # +2.47% against flow -0.80
    }
    pm, updates, penalties = evaluate_daily_post_mortem(
        today="2026-12-10",
        day_number=1,
        config=cfg,
        premarket_plan=plan,
        today_logs=logs,
        ref_prices=ref_prices,
        frames={s: pd.DataFrame() for s in cfg.symbols},
        intel_eod=GlobalIntelSnapshot(fetched_at="2026-12-10T06:45:00Z", regime="CAUTION"),
        flows_eod={},
        evaluations_eod=[],
    )
    naver_rev = next(r for r in pm.stock_reviews if r.symbol == "035420")
    assert naver_rev.verdict == "MISS_LOSS"
    assert "장중 추격 매수 손실" in naver_rev.mismatch_cause
    assert penalties == {"035420": pytest.approx(-0.06)}

    # Flow penalized (-0.80 against +2.47%/+3.17% rally) must decrease and NOT snap back
    diag_map = {fd.factor: fd for fd in pm.factor_diagnostics}
    assert diag_map["flow"].next_weight < diag_map["flow"].current_weight
    assert updates["flow_weight"]["to"] < 0.25
    assert updates["news_buy_threshold"] == {"from": 0.15, "to": 0.17}
    assert pm.overall_grade == "D"
    assert not any("전략 적중" in r for r in pm.tomorrow_reflections)


def test_post_mortem_grades_same_day_exit_using_actual_exit_price() -> None:
    cfg = ExperimentConfig(
        start_date="2026-12-10",
        end_date="2027-01-09",
        symbols=["000270", "068270"],
        news_buy_threshold=0.18,
    )
    plan = PreMarketStrategyPlan(
        date="2026-12-10",
        market_stance="SELECTIVE_BUY",
        stance_label="테스트",
        headline_summary="테스트",
        watch_list=[
            PreMarketStockPlan(
                symbol="000270",
                name="기아",
                current_price=100_000.0,
                category="WATCH",
                composite_score=0.05,
                news_score=0.0,
                flow_score=0.0,
                global_score=0.0,
                price_score=0.0,
                atr_stop_price=95_000.0,
                rationale="중립 관망",
            ),
        ],
        buy_candidates=[
            PreMarketStockPlan(
                symbol="068270",
                name="셀트리온",
                current_price=220_000.0,
                category="BUY_CANDIDATE",
                composite_score=0.25,
                news_score=0.20,
                flow_score=0.35,
                global_score=0.10,
                price_score=0.15,
                atr_stop_price=210_000.0,
                rationale="매수 후보",
            ),
        ],
    )
    today_logs = [
        TradeActionLog(
            date="2026-12-10",
            symbol="000270",
            symbol_name="기아",
            action="ORDER_BUY",
            quantity=100,
            price=100_000.0,
        ),
        TradeActionLog(
            date="2026-12-10",
            symbol="000270",
            symbol_name="기아",
            action="EOD_FLATTEN",
            quantity=100,
            price=98_000.0,
        ),
        TradeActionLog(
            date="2026-12-10",
            symbol="068270",
            symbol_name="셀트리온",
            action="ORDER_BUY",
            quantity=80,
            price=220_000.0,
        ),
        TradeActionLog(
            date="2026-12-10",
            symbol="068270",
            symbol_name="셀트리온",
            action="STOP_LOSS",
            quantity=80,
            price=210_100.0,  # -4.50% actual stop fill (not close 215,000)
        ),
    ]
    pm, _, penalties = evaluate_daily_post_mortem(
        today="2026-12-10",
        day_number=1,
        config=cfg,
        premarket_plan=plan,
        today_logs=today_logs,
        ref_prices={"000270": 97_000.0, "068270": 215_000.0},
        frames={s: pd.DataFrame() for s in cfg.symbols},
        intel_eod=GlobalIntelSnapshot(fetched_at="2026-12-10T06:45:00Z", regime="NEUTRAL"),
        flows_eod={},
        evaluations_eod=[],
    )
    by_sym = {r.symbol: r for r in pm.stock_reviews}
    # Kia was actually bought & flattened at 98,000 (-2.0%), NOT neutral!
    assert by_sym["000270"].trade_return_pct == pytest.approx(-2.0)
    assert by_sym["000270"].verdict == "MISS_LOSS"
    # Celltrion actual stop fill 210,100 vs entry 220,000 = -4.50%
    assert by_sym["068270"].trade_return_pct == pytest.approx(-4.5)
    assert by_sym["068270"].verdict == "MISS_LOSS"
    assert penalties["068270"] == pytest.approx(-0.08)


def test_rebalance_factor_weights_distributes_residuals_round_robin() -> None:
    from app.experiment.post_mortem import _rebalance_factor_weights

    # +0.02 on news/flow -> -0.04 residual split evenly (-0.02/-0.02) across global & price
    rebalanced = _rebalance_factor_weights(
        current={"news": 0.40, "flow": 0.25, "global": 0.20, "price": 0.15},
        deltas={"news": 0.02, "flow": 0.02, "global": 0.0, "price": 0.0},
        alignments={"news": 0.15, "flow": 0.12, "global": -0.04, "price": -0.05},
    )
    assert sum(rebalanced.values()) == pytest.approx(1.00, abs=1e-6)
    assert rebalanced["news"] == pytest.approx(0.42)
    assert rebalanced["flow"] == pytest.approx(0.27)
    assert rebalanced["global"] == pytest.approx(0.18)
    assert rebalanced["price"] == pytest.approx(0.13)


def test_rebalance_never_rewards_negative_alignment_factor_above_prior() -> None:
    from app.experiment.post_mortem import _rebalance_factor_weights

    # Exact 2026-12-18 case: news alignment is negative (-0.053) and already above prior (0.35).
    # Penalized flow/price freed +0.04; it MUST go to positive-alignment global, NOT news.
    dec18 = _rebalance_factor_weights(
        current={"news": 0.42, "flow": 0.25, "global": 0.20, "price": 0.13},
        deltas={"news": 0.0, "flow": -0.02, "global": 0.0, "price": -0.02},
        alignments={"news": -0.053, "flow": -0.153, "global": 0.036, "price": -0.107},
    )
    assert sum(dec18.values()) == pytest.approx(1.00, abs=1e-6)
    assert dec18["news"] <= 0.42
    assert dec18["global"] > 0.20

    # All-negative alignment case: freed weight mean-reverts toward below-prior factors,
    # NOT inflating news (0.44 > prior 0.35).
    all_neg = _rebalance_factor_weights(
        current={"news": 0.44, "flow": 0.23, "global": 0.22, "price": 0.11},
        deltas={"news": 0.0, "flow": -0.02, "global": 0.0, "price": -0.02},
        alignments={"news": -0.05, "flow": -0.15, "global": -0.02, "price": -0.11},
    )
    assert sum(all_neg.values()) == pytest.approx(1.00, abs=1e-6)
    assert all_neg["news"] <= 0.44


def test_post_mortem_holds_parameters_during_5_day_window_and_calibrates_on_day_5() -> None:
    from app.experiment.models import DailyPostMortem, StockPostMortem

    cfg = ExperimentConfig(
        start_date="2026-12-14",
        end_date="2027-01-13",
        symbols=["005930", "000660", "035420", "068270"],
        news_weight=0.35,
        flow_weight=0.25,
        global_weight=0.20,
        price_weight=0.20,
        news_buy_threshold=0.18,
    )
    assert cfg.calibration_interval_days == 5
    assert cfg.calibration_window_days == 5

    def _make_day_plan(dt: str) -> PreMarketStrategyPlan:
        return PreMarketStrategyPlan(
            date=dt,
            market_stance="SELECTIVE_BUY",
            stance_label="테스트",
            headline_summary="테스트",
            buy_candidates=[
                PreMarketStockPlan(
                    symbol="005930",
                    name="삼성전자",
                    current_price=100_000.0,
                    category="BUY_CANDIDATE",
                    composite_score=0.25,
                    news_score=0.50,
                    flow_score=-0.50,
                    global_score=0.40,
                    price_score=-0.30,
                    atr_stop_price=95_000.0,
                    rationale="테스트",
                ),
                PreMarketStockPlan(
                    symbol="000660",
                    name="SK하이닉스",
                    current_price=100_000.0,
                    category="BUY_CANDIDATE",
                    composite_score=0.22,
                    news_score=0.45,
                    flow_score=-0.40,
                    global_score=0.35,
                    price_score=-0.25,
                    atr_stop_price=95_000.0,
                    rationale="테스트",
                ),
            ],
            avoid_or_sell_list=[
                PreMarketStockPlan(
                    symbol="035420",
                    name="NAVER",
                    current_price=100_000.0,
                    category="AVOID_OR_SELL",
                    composite_score=-0.22,
                    news_score=-0.45,
                    flow_score=0.50,
                    global_score=-0.35,
                    price_score=0.35,
                    atr_stop_price=95_000.0,
                    rationale="테스트",
                ),
                PreMarketStockPlan(
                    symbol="068270",
                    name="셀트리온",
                    current_price=100_000.0,
                    category="AVOID_OR_SELL",
                    composite_score=-0.20,
                    news_score=-0.40,
                    flow_score=0.40,
                    global_score=-0.30,
                    price_score=0.30,
                    atr_stop_price=95_000.0,
                    rationale="테스트",
                ),
            ],
        )

    intel_ok = GlobalIntelSnapshot(fetched_at="2026-12-18T06:45:00Z", regime="NEUTRAL")
    ref_px = {
        "005930": 102_500.0,
        "000660": 102_200.0,
        "035420": 97_500.0,
        "068270": 97_800.0,
    }
    frames = {s: pd.DataFrame() for s in cfg.symbols}

    # Build 4 prior days with consistent news/global alignment (+), flow/price misalignment (-)
    prior_pms: list[DailyPostMortem] = []
    for day_idx, dt in enumerate(
        ("2026-12-14", "2026-12-15", "2026-12-16", "2026-12-17"), start=1
    ):
        reviews = [
            StockPostMortem(
                symbol="005930",
                name="삼성전자",
                planned_category="BUY_CANDIDATE",
                executed_action="HOLD",
                planned_price=100_000.0,
                close_price=102_500.0,
                intraday_return_pct=2.5,
                verdict="HIT",
                verdict_label="예측 적중",
                expected_composite=0.25,
                news_score=0.50,
                flow_score=-0.50,
                global_score=0.40,
                price_score=-0.30,
                mismatch_cause="ok",
            ),
            StockPostMortem(
                symbol="000660",
                name="SK하이닉스",
                planned_category="BUY_CANDIDATE",
                executed_action="HOLD",
                planned_price=100_000.0,
                close_price=102_200.0,
                intraday_return_pct=2.2,
                verdict="HIT",
                verdict_label="예측 적중",
                expected_composite=0.22,
                news_score=0.45,
                flow_score=-0.40,
                global_score=0.35,
                price_score=-0.25,
                mismatch_cause="ok",
            ),
            StockPostMortem(
                symbol="035420",
                name="NAVER",
                planned_category="AVOID_OR_SELL",
                executed_action="HOLD",
                planned_price=100_000.0,
                close_price=97_500.0,
                intraday_return_pct=-2.5,
                verdict="HIT",
                verdict_label="회피 적중",
                expected_composite=-0.22,
                news_score=-0.45,
                flow_score=0.50,
                global_score=-0.35,
                price_score=0.35,
                mismatch_cause="ok",
            ),
            StockPostMortem(
                symbol="068270",
                name="셀트리온",
                planned_category="AVOID_OR_SELL",
                executed_action="HOLD",
                planned_price=100_000.0,
                close_price=97_800.0,
                intraday_return_pct=-2.2,
                verdict="HIT",
                verdict_label="회피 적중",
                expected_composite=-0.20,
                news_score=-0.40,
                flow_score=0.40,
                global_score=-0.30,
                price_score=0.30,
                mismatch_cause="ok",
            ),
        ]
        prior_pms.append(
            DailyPostMortem(
                date=dt,
                day_number=day_idx,
                overall_grade="A",
                verdict_summary="ok",
                hit_rate_pct=100.0,
                stock_reviews=reviews,
            )
        )

    # Day 4 (3 prior + today = 4 < 5): hold weights & log accumulation message
    pm_d4, updates_d4, _ = evaluate_daily_post_mortem(
        today="2026-12-17",
        day_number=4,
        config=cfg,
        premarket_plan=_make_day_plan("2026-12-17"),
        today_logs=[],
        ref_prices=ref_px,
        frames=frames,
        intel_eod=intel_ok,
        flows_eod={},
        evaluations_eod=[],
        historical_post_mortems=prior_pms[:3],
        last_calibration_date=None,
    )
    assert updates_d4 == {}
    assert all(fd.next_weight == fd.current_weight for fd in pm_d4.factor_diagnostics)
    assert any("표본 누적 중" in ref for ref in pm_d4.tomorrow_reflections)

    # Day 5 (4 prior + today = 5 >= 5): calibrate weights from pooled 5-day reviews
    pm_d5, updates_d5, _ = evaluate_daily_post_mortem(
        today="2026-12-18",
        day_number=5,
        config=cfg,
        premarket_plan=_make_day_plan("2026-12-18"),
        today_logs=[],
        ref_prices=ref_px,
        frames=frames,
        intel_eod=intel_ok,
        flows_eod={},
        evaluations_eod=[],
        historical_post_mortems=prior_pms,
        last_calibration_date=None,
    )
    assert updates_d5
    next_w = {fd.factor: fd.next_weight for fd in pm_d5.factor_diagnostics}
    assert sum(next_w.values()) == pytest.approx(1.00, abs=1e-6)
    assert next_w["news"] > cfg.news_weight
    assert next_w["flow"] < cfg.flow_weight


def test_post_mortem_param_updates_sum_to_one_across_ieee754_01_boundaries() -> None:
    from app.experiment.models import DailyPostMortem, StockPostMortem

    # Exact reviewer repro: 0.35 / 0.25 / 0.20 / 0.20 with 0.01 boundary moves
    # (abs(0.21 - 0.20) == 0.009999999999999981 < 0.01 in IEEE-754 float).
    cfg = ExperimentConfig(
        start_date="2026-12-14",
        end_date="2027-01-13",
        symbols=["005930", "000660", "035420", "068270"],
        news_weight=0.35,
        flow_weight=0.25,
        global_weight=0.20,
        price_weight=0.20,
        calibration_interval_days=1,
        calibration_window_days=1,
    )
    # Construct duplicate historical dates to also verify deduplication
    dup_pm = DailyPostMortem(
        date="2026-12-17",
        day_number=4,
        overall_grade="B",
        verdict_summary="dup",
        hit_rate_pct=60.0,
        stock_reviews=[
            StockPostMortem(
                symbol="005930",
                name="삼성전자",
                planned_category="WATCH",
                executed_action="HOLD",
                planned_price=100_000.0,
                close_price=101_000.0,
                intraday_return_pct=1.0,
                verdict="NEUTRAL",
                verdict_label="관망",
                expected_composite=0.0,
                news_score=0.5,
                flow_score=0.5,
                global_score=0.5,
                price_score=0.5,
                mismatch_cause="ok",
            )
        ],
    )
    plan = PreMarketStrategyPlan(
        date="2026-12-18",
        market_stance="SELECTIVE_BUY",
        stance_label="테스트",
        headline_summary="테스트",
        buy_candidates=[
            PreMarketStockPlan(
                symbol=sym,
                name=sym,
                current_price=100_000.0,
                category="BUY_CANDIDATE",
                composite_score=0.30,
                news_score=0.50,
                flow_score=0.50,
                global_score=0.50,
                price_score=0.50,
                atr_stop_price=95_000.0,
                rationale="ok",
            )
            for sym in ("005930", "000660", "035420", "068270")
        ],
    )
    pm, updates, _ = evaluate_daily_post_mortem(
        today="2026-12-18",
        day_number=5,
        config=cfg,
        premarket_plan=plan,
        today_logs=[],
        ref_prices={sym: 103_000.0 for sym in cfg.symbols},
        frames={sym: pd.DataFrame() for sym in cfg.symbols},
        intel_eod=GlobalIntelSnapshot(fetched_at="2026-12-18T06:45:00Z", regime="NEUTRAL"),
        flows_eod={},
        evaluations_eod=[],
        historical_post_mortems=[dup_pm, dup_pm],
    )
    merged = {
        "news_weight": cfg.news_weight,
        "flow_weight": cfg.flow_weight,
        "global_weight": cfg.global_weight,
        "price_weight": cfg.price_weight,
    }
    for k, diff in updates.items():
        if k in merged:
            merged[k] = float(diff["to"])
    assert sum(merged.values()) == pytest.approx(1.00, abs=1e-6)
    assert sum(fd.next_weight for fd in pm.factor_diagnostics) == pytest.approx(1.00, abs=1e-6)


def test_rebalance_tier2b_prefers_least_negative_alignment_below_prior() -> None:
    from app.experiment.post_mortem import _rebalance_factor_weights

    res = _rebalance_factor_weights(
        current={"news": 0.25, "flow": 0.35, "global": 0.20, "price": 0.20},
        deltas={"news": -0.03, "flow": -0.02, "global": -0.02, "price": -0.02},
        alignments={"news": -0.30, "flow": -0.10, "global": -0.10, "price": -0.10},
    )
    assert sum(res.values()) == pytest.approx(1.00, abs=1e-6)
    # Least-negative factors below prior (global, price) refill to prior 0.20 FIRST,
    # so news only receives the unavoidable remaining +0.05 (0.27, NOT 0.31).
    assert res["global"] == pytest.approx(0.20)
    assert res["price"] == pytest.approx(0.20)
    assert res["news"] == pytest.approx(0.27)
    assert res["flow"] == pytest.approx(0.33)
