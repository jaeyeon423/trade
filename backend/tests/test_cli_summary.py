from __future__ import annotations

from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from app.broker.hybrid_mock import HybridMockBroker
from app.broker.paper_broker import PaperBroker
from app.config import Settings
from app.experiment.arena import ArenaExperimentManager
from app.experiment.cli_summary import (
    _display_width,
    _format_krw_short,
    _pad_left,
    _pad_right,
    _wrap_width,
    build_arena_terminal_summary,
    build_terminal_summary,
)
from app.experiment.manager import MockExperimentManager
from app.experiment.models import (
    DailyPostMortem,
    DailySnapshot,
    ExperimentConfig,
    PreMarketStockPlan,
    PreMarketStrategyPlan,
    TradeActionLog,
)
from app.experiment.report_store import ReportBlobStore
from app.market_intel.service import GlobalMarketIntelService
from app.models.schemas import OrderRequest, OrderSide, OrderType, StrategyName

KST = ZoneInfo("Asia/Seoul")


def _mock_settings() -> Settings:
    return Settings(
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


def test_cjk_display_width_and_padding() -> None:
    assert _display_width("현대차") == 6
    assert _display_width("현대차(005380)") == 14
    assert _display_width("\x1b[31m현대차\x1b[0m") == 6
    assert _display_width(_pad_right("현대차(005380)", 18)) == 18
    assert _display_width(_pad_left("100,000원", 12)) == 12


async def test_build_terminal_summary_offline_and_live(tmp_path: Path) -> None:
    paper = PaperBroker(initial_cash=100_000_000.0)
    settings = _mock_settings()
    mgr = MockExperimentManager(
        settings,
        base_dir=tmp_path,
        intel_service=GlobalMarketIntelService(enabled=False),
    )

    uninit = await build_terminal_summary(mgr, color=False)
    assert "아직 실험이 초기화되지 않았습니다" in uninit

    cfg = ExperimentConfig(
        start_date="2026-12-10",
        end_date="2027-01-09",
        execution_mode="hybrid_local",
        local_initial_cash=100_000_000.0,
    )
    mgr.save_config(cfg)

    hyb = HybridMockBroker(paper, mgr.ledger_path, initial_cash=100_000_000.0)
    buy_rec = await hyb.place_order(
        OrderRequest(symbol="005380", side=OrderSide.BUY, order_type=OrderType.MARKET, quantity=10)
    )
    # Increase price and sell 3 shares to produce both realized and unrealized PnL
    prev_q = paper._quotes["005380"]
    bumped_px = round(prev_q.price * 1.05, 0)
    paper._quotes["005380"] = prev_q.model_copy(update={"price": bumped_px})
    sell_rec = await hyb.place_order(
        OrderRequest(symbol="005380", side=OrderSide.SELL, order_type=OrderType.MARKET, quantity=3)
    )
    await hyb.get_account_summary()

    state = mgr.load_state()
    state.initial_equity = 100_000_000.0
    state.peak_equity = 100_500_000.0
    state.trade_logs = [
        TradeActionLog(
            date="2026-12-10",
            symbol="005380",
            symbol_name="현대차",
            action="ORDER_BUY",
            quantity=10,
            price=buy_rec.filled_price,
            order_id=buy_rec.order_id,
        ),
        TradeActionLog(
            date="2026-12-10",
            symbol="005930",
            symbol_name="삼성전자",
            action="HOLD",
            quantity=0,
            price=72_500.0,
        ),
        TradeActionLog(
            date="2026-12-10",
            symbol="005380",
            symbol_name="현대차",
            action="ORDER_SELL",
            quantity=3,
            price=sell_rec.filled_price,
            order_id=sell_rec.order_id,
        ),
    ]
    state.post_mortems = [
        DailyPostMortem(
            date="2026-12-10",
            day_number=1,
            overall_grade="A",
            verdict_summary="등급 A (방향 적중률 87.5%)",
            hit_rate_pct=87.5,
            universe_avg_return_pct=1.2,
            tomorrow_reflections=["전략 적중으로 기존 가중치 유지"],
        )
    ]
    state.next_day_lessons = ["전략 적중으로 기존 가중치 유지"]
    mgr.save_state(state)

    offline_plain = await build_terminal_summary(mgr, live=False, show_all_logs=False, color=False)
    assert "\x1b" not in offline_plain
    assert "현대차(005380)" in offline_plain
    assert "7주" in offline_plain
    assert "매수체결" in offline_plain
    assert "매도체결" in offline_plain
    assert "삼성전자(005930)" not in offline_plain  # HOLD filtered when show_all_logs=False
    assert "등급 A" in offline_plain

    offline_all = await build_terminal_summary(mgr, live=False, show_all_logs=True, color=True)
    assert "\x1b[" in offline_all
    assert "삼성전자(005930)" in offline_all

    # Live mode queries injected live broker (mark-to-market using live price)
    paper2 = PaperBroker(initial_cash=100_000_000.0)
    prev_q2 = paper2._quotes["005380"]
    higher_px = round(bumped_px * 1.03, 0)
    paper2._quotes["005380"] = prev_q2.model_copy(update={"price": higher_px})
    live_hyb = HybridMockBroker(paper2, mgr.ledger_path)
    mgr_live = MockExperimentManager(
        settings,
        base_dir=tmp_path,
        broker=live_hyb,
        intel_service=GlobalMarketIntelService(enabled=False),
    )
    live_txt = await build_terminal_summary(mgr_live, live=True, color=False)
    assert "실시간 시세 반영" in live_txt
    assert f"{higher_px:,.0f}원" in live_txt
    assert max(_display_width(line) for line in offline_plain.splitlines()) <= 78


def test_format_helpers_and_wrapping() -> None:
    assert _format_krw_short(185_000_000) == "1.85억"
    assert _format_krw_short(40_600_000) == "4,060만"
    assert _format_krw_short(8_500) == "8,500원"
    wrapped = _wrap_width("가나다라마바사아자차카타파하", 10)
    assert len(wrapped) == 3
    assert all(_display_width(line) <= 10 for line in wrapped)


async def test_arena_terminal_summary_shows_last_closed_day_brief_and_grouped_holdings(
    tmp_path: Path,
) -> None:
    settings = _mock_settings()
    arena_mgr = ArenaExperimentManager(
        settings,
        base_dir=tmp_path,
        intel_service=GlobalMarketIntelService(enabled=False),
        report_store=ReportBlobStore(settings, local_dir=tmp_path, cloud_enabled=False),
    )
    arena_mgr.init_arena(500_000_000.0, now_kst=datetime(2026, 12, 14, 8, 0, tzinfo=KST))

    # Record two prior closed trading days (yesterday +2,421,900 KRW / +0.49%)
    arena_state = arena_mgr.load_arena_state()
    arena_state.daily_snapshots = [
        DailySnapshot(
            date="2026-12-22",
            day_number=9,
            strategy=StrategyName.NEWS_CATALYST,
            total_equity=497_440_783.0,
            cash=314_369_483.0,
            unrealized_pnl=2_214_500.0,
            daily_return_pct=0.01,
            cumulative_return_pct=-0.51,
            benchmark_cum_return_pct=0.95,
            alpha_pct=-1.46,
            mdd_pct=0.59,
            open_positions_count=5,
            trades_today=10,
        ),
        DailySnapshot(
            date="2026-12-23",
            day_number=10,
            strategy=StrategyName.NEWS_CATALYST,
            total_equity=499_862_683.0,
            cash=314_369_483.0,
            unrealized_pnl=4_636_400.0,
            daily_return_pct=0.49,
            cumulative_return_pct=-0.03,
            benchmark_cum_return_pct=1.98,
            alpha_pct=-2.01,
            mdd_pct=0.13,
            open_positions_count=5,
            trades_today=0,
        ),
    ]
    arena_mgr.save_arena_state(arena_state)

    # Seed representative arm with premarket plan, prior post-mortem, and one holding
    arena_cfg = arena_mgr.load_arena_config()
    rep_def = next(a for a in arena_cfg.arms if a.arm_id == "adaptive_news")
    rep_mgr = arena_mgr._arm_manager(rep_def)
    paper = PaperBroker(initial_cash=100_000_000.0)
    hyb = HybridMockBroker(paper, rep_mgr.ledger_path, initial_cash=100_000_000.0)
    await hyb.place_order(
        OrderRequest(symbol="000270", side=OrderSide.BUY, order_type=OrderType.MARKET, quantity=50)
    )
    await hyb.get_account_summary()

    rep_state = rep_mgr.load_state()
    rep_state.daily_snapshots = [
        DailySnapshot(
            date="2026-12-23",
            day_number=10,
            strategy=StrategyName.NEWS_CATALYST,
            total_equity=99_507_888.0,
            cash=58_902_888.0,
            unrealized_pnl=1_502_000.0,
            daily_return_pct=0.52,
            cumulative_return_pct=-0.49,
            benchmark_cum_return_pct=1.98,
            alpha_pct=-2.47,
            mdd_pct=0.65,
            open_positions_count=1,
            trades_today=0,
        )
    ]
    rep_state.post_mortems = [
        DailyPostMortem(
            date="2026-12-23",
            day_number=10,
            overall_grade="B",
            verdict_summary="등급 B (방향 적중률 75.0%)",
            hit_rate_pct=75.0,
            universe_avg_return_pct=1.0,
        )
    ]
    rep_state.latest_premarket_plan = PreMarketStrategyPlan(
        date="2026-12-24",
        market_stance="SELECTIVE_BUY",
        stance_label="경계 속 선별 매수",
        headline_summary="테스트",
        buy_candidates=[
            PreMarketStockPlan(
                symbol="000270",
                name="기아",
                current_price=109_900.0,
                category="BUY_CANDIDATE",
                composite_score=0.35,
                news_score=0.25,
                rationale="강세",
            )
        ],
        avoid_or_sell_list=[
            PreMarketStockPlan(
                symbol="000660",
                name="SK하이닉스",
                current_price=1_182_000.0,
                category="AVOID_OR_SELL",
                composite_score=-0.30,
                news_score=-0.20,
                rationale="약세",
            )
        ],
    )
    rep_mgr.save_state(rep_state)

    out = await build_arena_terminal_summary(arena_mgr, live=False, limit=5, color=False)
    # Check arena summary with no trades today (simulate prior-day saved state)
    assert "12/23 마감" in out
    assert "+0.49%" in out
    assert "+2,421,900원" in out
    assert "+0.52%" in out
    assert "전략 브리핑 (12/24 장전)" in out
    assert "경계 속 선별 매수" in out
    assert "매수후보: 기아" in out
    assert "└─ 기아" in out
    assert "->" in out
    assert max(_display_width(line) for line in out.splitlines()) <= 78

