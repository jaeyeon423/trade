from __future__ import annotations

from pathlib import Path

from app.broker.hybrid_mock import HybridMockBroker
from app.broker.paper_broker import PaperBroker
from app.config import Settings
from app.experiment.cli_summary import (
    _display_width,
    _pad_left,
    _pad_right,
    build_terminal_summary,
)
from app.experiment.manager import MockExperimentManager
from app.experiment.models import (
    DailyPostMortem,
    ExperimentConfig,
    TradeActionLog,
)
from app.market_intel.service import GlobalMarketIntelService
from app.models.schemas import OrderRequest, OrderSide, OrderType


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
