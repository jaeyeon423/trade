from __future__ import annotations

from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from app.broker.base import (
    BrokerClient,
    BrokerError,
    InsufficientFundsError,
    InsufficientSharesError,
    OrderNotFoundError,
)
from app.broker.hybrid_mock import HybridMockBroker
from app.config import Settings
from app.experiment.manager import MockExperimentManager
from app.experiment.models import ExperimentConfig
from app.experiment.report_store import ReportBlobStore
from app.market_intel.models import InvestorFlow
from app.market_intel.service import GlobalMarketIntelService
from app.models.schemas import (
    AccountSummary,
    Candle,
    OrderRecord,
    OrderRequest,
    OrderSide,
    OrderType,
    QuoteTick,
    SymbolInfo,
)

KST = ZoneInfo("Asia/Seoul")


class _StubMarketDataBroker(BrokerClient):
    def __init__(self, initial_prices: dict[str, float]) -> None:
        self.prices = dict(initial_prices)
        self.ref_calls = 0
        self.closed = False
        self.flows: dict[str, InvestorFlow] = {
            "005930": InvestorFlow(
                symbol="005930",
                date="2026-12-10",
                foreign_net_1d=25_000,
                institution_net_1d=10_000,
                foreign_net_3d=50_000,
                institution_net_3d=20_000,
                flow_score=0.8,
                summary="외국인·기관 동반 순매수",
            )
        }

    async def get_account_summary(self) -> AccountSummary:
        return AccountSummary(
            account_no="STUB",
            cash=0.0,
            total_equity=0.0,
            daily_start_equity=0.0,
            daily_pnl=0.0,
            daily_pnl_pct=0.0,
            unrealized_pnl=0.0,
            positions=[],
        )

    async def get_daily_candles(self, symbol: str, days: int = 90) -> list[Candle]:
        px = self.prices[symbol]
        return [
            Candle(
                date="2026-12-09",
                open=px,
                high=px * 1.01,
                low=px * 0.99,
                close=px,
                volume=100_000,
            ),
            Candle(
                date="2026-12-10",
                open=px,
                high=px * 1.01,
                low=px * 0.99,
                close=px,
                volume=120_000,
            ),
        ][-days:]

    async def place_order(self, order: OrderRequest) -> OrderRecord:
        raise BrokerError("Real Kiwoom mock order disabled in stub")

    async def cancel_order(
        self, order_id: str, symbol: str = "", quantity: int = 0
    ) -> OrderRecord:
        raise BrokerError("Cancel disabled in stub")

    async def list_orders(self) -> list[OrderRecord]:
        return []

    def list_symbols(self) -> list[SymbolInfo]:
        return [
            SymbolInfo(
                symbol=sym,
                name="삼성전자" if sym == "005930" else sym,
                market="KOSPI",
                quote=self.get_quote(sym),
            )
            for sym in self.prices
        ]

    def get_quote(self, symbol: str) -> QuoteTick:
        return QuoteTick(
            symbol=symbol,
            name="삼성전자" if symbol == "005930" else symbol,
            price=self.prices[symbol],
            change=0.0,
            change_pct=0.0,
            volume=100_000,
        )

    async def get_reference_price(self, symbol: str) -> float:
        self.ref_calls += 1
        return self.prices[symbol]

    async def get_investor_flow(self, symbol: str) -> InvestorFlow | None:
        return self.flows.get(symbol)

    async def aclose(self) -> None:
        self.closed = True


async def test_hybrid_buy_sell_fees_weighted_avg_and_persistence(tmp_path: Path) -> None:
    ledger_path = tmp_path / "paper_ledger.json"
    stub = _StubMarketDataBroker({"005930": 100_000.0})
    broker = HybridMockBroker(
        stub,
        ledger_path,
        initial_cash=10_000_000.0,
        price_cache_ttl_sec=0.0,
    )

    buy1 = await broker.place_order(
        OrderRequest(symbol="005930", side=OrderSide.BUY, order_type=OrderType.MARKET, quantity=10)
    )
    assert buy1.order_id.startswith("HYB-")
    assert buy1.filled_price == 100_000.0
    # 1,000,000 * 0.00015 = 150.0 fee
    summary1 = await broker.get_account_summary()
    assert summary1.cash == pytest.approx(8_999_850.0)
    assert summary1.positions[0].avg_price == pytest.approx(100_000.0)

    # Second buy at 110,000 -> weighted avg = (10*100k + 10*110k)/20 = 105,000
    stub.prices["005930"] = 110_000.0
    await broker.place_order(
        OrderRequest(symbol="005930", side=OrderSide.BUY, order_type=OrderType.MARKET, quantity=10)
    )
    # buy2 fee = 1,100,000 * 0.00015 = 165.0; remaining cash = 8,999,850 - 1,100,165 = 7,899,685
    summary2 = await broker.get_account_summary()
    assert summary2.cash == pytest.approx(7_899_685.0)
    assert summary2.positions[0].quantity == 20
    assert summary2.positions[0].avg_price == pytest.approx(105_000.0)
    # Mark-to-market at 110,000: 20 * 110,000 = 2,200,000; unrealized = 100,000
    assert summary2.positions[0].market_value == pytest.approx(2_200_000.0)
    assert summary2.total_equity == pytest.approx(10_099_685.0)

    # Reload from disk into a fresh instance and sell 5 shares at 120,000
    stub.prices["005930"] = 120_000.0
    reloaded = HybridMockBroker(stub, ledger_path, price_cache_ttl_sec=0.0)
    sell_rec = await reloaded.place_order(
        OrderRequest(symbol="005930", side=OrderSide.SELL, order_type=OrderType.MARKET, quantity=5)
    )
    assert sell_rec.filled_price == 120_000.0
    # gross = 600,000; fee+tax = 600,000 * 0.00165 = 990.0; proceeds = 599,010.0
    # realized PnL = 599,010 - (5 * 105,000) = 74,010.0
    summary3 = await reloaded.get_account_summary()
    assert summary3.cash == pytest.approx(8_498_695.0)
    assert summary3.positions[0].quantity == 15
    orders = await reloaded.list_orders()
    assert len(orders) == 3
    assert ledger_path.exists()
    assert reloaded._ledger.realized_pnl == pytest.approx(74_010.0)


async def test_hybrid_validations_limit_cancel_and_delegation(tmp_path: Path) -> None:
    ledger_path = tmp_path / "paper_ledger.json"
    stub = _StubMarketDataBroker({"005930": 100_000.0})
    broker = HybridMockBroker(
        stub,
        ledger_path,
        initial_cash=500_000.0,
        price_cache_ttl_sec=60.0,
    )

    candles = await broker.get_daily_candles("005930", days=2)
    assert len(candles) == 2
    assert await broker.get_reference_price("005930") == 100_000.0
    # Cached hit does not hit stub again
    await broker.get_reference_price("005930")
    assert stub.ref_calls == 1

    flow = await broker.get_investor_flow("005930")
    assert flow is not None and flow.flow_score == pytest.approx(0.8)
    assert len(broker.list_symbols()) == 1

    with pytest.raises(InsufficientFundsError):
        await broker.place_order(
            OrderRequest(
                symbol="005930", side=OrderSide.BUY, order_type=OrderType.MARKET, quantity=10
            )
        )

    with pytest.raises(InsufficientSharesError):
        await broker.place_order(
            OrderRequest(
                symbol="005930", side=OrderSide.SELL, order_type=OrderType.MARKET, quantity=1
            )
        )

    resting = await broker.place_order(
        OrderRequest(
            symbol="005930",
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            quantity=2,
            price=95_000.0,
        )
    )
    assert resting.status.value == "OPEN"
    cancelled = await broker.cancel_order(resting.order_id)
    assert cancelled.status.value == "CANCELLED"

    with pytest.raises(OrderNotFoundError):
        await broker.cancel_order("HYB-NOTFOUND")

    await broker.aclose()
    assert stub.closed is True


async def test_experiment_manager_hybrid_local_end_to_end(tmp_path: Path) -> None:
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
        intel_service=GlobalMarketIntelService(enabled=False),
        report_store=store,
    )
    cfg = ExperimentConfig(
        start_date="2026-12-10",
        end_date="2027-01-09",
        execution_mode="hybrid_local",
        local_initial_cash=100_000_000.0,
    )
    mgr.save_config(cfg)

    morning_dt = datetime(2026, 12, 10, 8, 30, tzinfo=KST)
    pre_res = await mgr.run_premarket_briefing(now_kst=morning_dt)
    assert pre_res["status"] == "PREMARKET_BRIEFED"
    assert mgr.ledger_path.exists()

    snap = await store.load_snapshot()
    assert snap is not None
    assert "하이브리드 모의계좌" in snap.account.account_label
    assert snap.premarket_plan is not None
    assert any("하이브리드 모의체결" in rule for rule in snap.premarket_plan.execution_rules)

    trade_dt = datetime(2026, 12, 10, 9, 25, tzinfo=KST)
    trade_res = await mgr.run_trade_session(now_kst=trade_dt)
    assert trade_res["status"] == "EXECUTED"


async def test_aggressive_sizing_caution_override_and_scale_in_idempotency(
    tmp_path: Path,
) -> None:
    from app.broker.paper_broker import PaperBroker
    from app.market_intel.models import (
        GlobalIntelSnapshot,
        MacroIndicator,
        SymbolNewsSummary,
    )

    class _CautionIntel(GlobalMarketIntelService):
        def __init__(self) -> None:
            super().__init__(enabled=False)

        async def get_snapshot(self, *, force_refresh: bool = False) -> GlobalIntelSnapshot:
            return GlobalIntelSnapshot(
                fetched_at="2026-12-10T00:00:00Z",
                regime="CAUTION",
                buy_size_multiplier=0.5,
                tighten_stops=True,
                macro_indicators=[
                    MacroIndicator(
                        symbol="^GSPC",
                        name="S&P 500",
                        price=7000.0,
                        change_1d_pct=0.1,
                        change_5d_pct=0.2,
                    )
                ],
                symbol_news={
                    "005380": SymbolNewsSummary(
                        symbol="005380",
                        name="현대차",
                        sentiment_score=0.70,
                        headline_count=3,
                        bias="BULLISH",
                        top_headline="현대차 실적 호조",
                        top_source="매일경제",
                        catalysts=["호조"],
                    )
                },
            )

    paper = PaperBroker(initial_cash=100_000_000.0)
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
        broker=paper,
        intel_service=_CautionIntel(),
        report_store=store,
    )

    # First hold a small under-allocated position in 005380 (~2.4M KRW)
    await paper.place_order(
        OrderRequest(symbol="005380", side=OrderSide.BUY, order_type=OrderType.MARKET, quantity=10)
    )
    # Aggressive config overrides settings.max_single_order_krw (10M -> 25M) and scales in!
    mgr.save_config(
        ExperimentConfig(
            start_date="2026-12-10",
            end_date="2027-01-09",
            symbols=["005380"],
            per_symbol_max_weight_pct=30.0,
            target_volatility_pct=60.0,
            max_single_order_krw=25_000_000.0,
            caution_size_multiplier=0.75,
            news_buy_threshold=0.15,
            allow_scale_in=True,
        )
    )

    trade_dt = datetime(2026, 12, 10, 9, 55, tzinfo=KST)
    res1 = await mgr.run_trade_session(now_kst=trade_dt)
    assert res1["status"] == "EXECUTED"
    act1 = res1["actions"][0]
    assert act1["action"] == "ORDER_BUY"
    assert act1["quantity"] > 10
    # Scaled-in notional exceeded the 10M settings cap thanks to config override 25M
    assert act1["quantity"] * act1["price"] > 10_000_000.0

    state_after = mgr.load_state()
    assert "2026-12-10:005380:TOPUP" in state_after.executed_order_keys

    # Running a second time same day does NOT double top-up
    res2 = await mgr.run_trade_session(now_kst=trade_dt)
    assert res2["actions"][0]["action"] in {"SKIP_IDEMPOTENT", "SKIP_ALREADY_HELD"}


async def test_hybrid_persists_updated_last_price_to_ledger_disk(tmp_path: Path) -> None:
    ledger_path = tmp_path / "paper_ledger.json"
    stub = _StubMarketDataBroker({"005930": 100_000.0})
    broker = HybridMockBroker(stub, ledger_path, initial_cash=10_000_000.0, price_cache_ttl_sec=0.0)
    await broker.place_order(
        OrderRequest(symbol="005930", side=OrderSide.BUY, order_type=OrderType.MARKET, quantity=5)
    )
    stub.prices["005930"] = 104_500.0
    # Calling get_reference_price before get_account_summary must NOT suppress disk persistence
    assert await broker.get_reference_price("005930") == 104_500.0
    await broker.get_account_summary()

    reloaded = HybridMockBroker(stub, ledger_path, price_cache_ttl_sec=0.0)
    assert reloaded._ledger.positions["005930"].last_price == pytest.approx(104_500.0)
