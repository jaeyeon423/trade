from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi.testclient import TestClient

from app.broker.paper_broker import PaperBroker
from app.config import LiveTradingDisabledError, Settings
from app.experiment.manager import MockExperimentManager, assert_mock_only
from app.experiment.models import (
    ExperimentConfig,
    PublishedReportSnapshot,
    ReportAccountOverview,
    ReportStrategySummary,
    SymbolEvaluationSummary,
)
from app.experiment.report_store import ReportBlobStore
from app.main import create_app
from app.market_intel.models import GlobalIntelSnapshot
from app.market_intel.service import GlobalMarketIntelService
from app.models.schemas import Candle, OrderRequest, OrderSide, OrderType, StrategyName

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


def test_assert_mock_only_blocks_live_environment() -> None:
    with pytest.raises(LiveTradingDisabledError):
        assert_mock_only(Settings(kiwoom_env="live", live_trading_enabled=False))
    with pytest.raises(LiveTradingDisabledError):
        assert_mock_only(
            Settings(kiwoom_env="live", live_trading_enabled=True, api_auth_token="test-token")
        )
    assert_mock_only(_mock_settings())


async def test_trade_session_market_hours_idempotency_and_stop_loss(tmp_path: Path) -> None:
    broker = PaperBroker(initial_cash=100_000_000.0)
    mgr = MockExperimentManager(
        _mock_settings(),
        base_dir=tmp_path,
        broker=broker,
        intel_service=GlobalMarketIntelService(enabled=False),
    )

    after_hours = datetime(2026, 12, 10, 16, 0, tzinfo=KST)
    outside = await mgr.run_trade_session(now_kst=after_hours)
    assert outside["status"] == "OUTSIDE_MARKET_HOURS"

    market_dt = datetime(2026, 12, 10, 9, 20, tzinfo=KST)
    dry_res = await mgr.run_trade_session(dry_run=True, now_kst=market_dt)
    assert dry_res["status"] == "DRY_RUN"
    assert len(dry_res["actions"]) == 8

    # Force strong breakout candle on 005930 so a real BUY executes and is idempotent on rerun
    c_list = broker._candles["005930"]
    base_close = c_list[-2].close
    # Ensure close[-2] >= sma20[-2]
    for i in range(-25, -1):
        c_list[i] = c_list[i].model_copy(
            update={"close": base_close * (1.0 + (i + 25) * 0.002), "open": base_close}
        )
    breakout_px = round(c_list[-2].close * 1.08, 0)
    c_list[-1] = Candle(
        date=c_list[-1].date,
        open=c_list[-2].close,
        high=breakout_px * 1.01,
        low=c_list[-2].close * 0.99,
        close=breakout_px,
        volume=2_000_000,
    )
    broker._quotes["005930"] = broker._quotes["005930"].model_copy(update={"price": breakout_px})

    exec1 = await mgr.run_trade_session(now_kst=market_dt)
    assert exec1["status"] == "EXECUTED"
    samsung_act1 = next(a for a in exec1["actions"] if a["symbol"] == "005930")
    assert samsung_act1["action"] == "ORDER_BUY"

    # Simulate position cleared by broker, rerun same day -> SKIP_IDEMPOTENT
    held_acc = await broker.get_account_summary()
    held_pos = next(p for p in held_acc.positions if p.symbol == "005930")
    await broker.place_order(
        OrderRequest(
            symbol="005930",
            side=OrderSide.SELL,
            order_type=OrderType.MARKET,
            quantity=held_pos.quantity,
        )
    )
    exec2 = await mgr.run_trade_session(now_kst=market_dt)
    samsung_act2 = next(a for a in exec2["actions"] if a["symbol"] == "005930")
    assert samsung_act2["action"] == "SKIP_IDEMPOTENT"

    # Buy 000660 and crash its price to verify protective ATR STOP_LOSS execution
    await broker.place_order(
        OrderRequest(symbol="000660", side=OrderSide.BUY, order_type=OrderType.MARKET, quantity=5)
    )
    hynix_last = broker._candles["000660"][-1].close
    crash_px = round(hynix_last * 0.70, 0)
    broker._candles["000660"][-1] = broker._candles["000660"][-1].model_copy(
        update={"close": crash_px, "low": crash_px}
    )
    broker._quotes["000660"] = broker._quotes["000660"].model_copy(update={"price": crash_px})

    exec3 = await mgr.run_trade_session(now_kst=market_dt)
    hynix_act = next(a for a in exec3["actions"] if a["symbol"] == "000660")
    assert hynix_act["action"] in {"STOP_LOSS", "TRAILING_STOP"}


async def test_review_and_improve_writes_reports_and_tightens_defense_on_mdd(
    tmp_path: Path,
) -> None:
    broker = PaperBroker(initial_cash=100_000_000.0)
    mgr = MockExperimentManager(
        _mock_settings(),
        base_dir=tmp_path,
        broker=broker,
        intel_service=GlobalMarketIntelService(enabled=False),
    )

    day1 = datetime(2026, 12, 10, 15, 45, tzinfo=KST)
    rev1 = await mgr.run_review_and_improve(now_kst=day1)
    assert rev1["status"] == "REVIEWED"
    assert rev1["day_number"] == 1
    assert len(rev1["ranked_strategies"]) == 4
    report_path = Path(rev1["report_path"])
    assert report_path.exists()
    assert mgr.changelog_path.exists()
    assert mgr.config_path.exists()
    assert mgr.state_path.exists()

    status = mgr.get_status()
    assert status["initialized"] is True
    assert status["days_recorded"] == 1

    # Simulate >= 6% drawdown on Day 2 -> triggers DEFENSE_TIGHTEN automatically
    state = mgr.load_state()
    state.peak_equity = 110_000_000.0
    mgr.save_state(state)
    day2 = datetime(2026, 12, 11, 15, 45, tzinfo=KST)
    rev2 = await mgr.run_review_and_improve(now_kst=day2)
    assert rev2["tuning"]["action"] == "DEFENSE_TIGHTEN"
    cfg = mgr.load_or_init_config(day2)
    assert cfg.target_volatility_pct == 13.0
    assert cfg.stop_loss_atr_mult == 1.5
    assert cfg.news_buy_threshold == 0.26
    assert cfg.strategy == StrategyName.NEWS_CATALYST


async def test_news_catalyst_experiment_trade_executes_buy_and_sell_on_symbol_news(
    tmp_path: Path,
) -> None:
    import json

    def _yahoo(closes: list[float]) -> bytes:
        return json.dumps(
            {
                "chart": {
                    "result": [
                        {
                            "meta": {"regularMarketPrice": closes[-1]},
                            "indicators": {"quote": [{"close": closes}]},
                        }
                    ]
                }
            }
        ).encode("utf-8")

    def _rss(titles: list[str]) -> bytes:
        items = "".join(
            f"<item><title>{t}</title><source>매일경제</source>"
            "<pubDate>Thu, 10 Dec 2026 00:00:00 GMT</pubDate></item>"
            for t in titles
        )
        return f"<rss><channel>{items}</channel></rss>".encode()

    def news_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "finance.yahoo.com" in url:
            if "%5EVIX" in url:
                return httpx.Response(200, content=_yahoo([16.0, 15.0]))
            return httpx.Response(200, content=_yahoo([1000.0, 1015.0]))
        if "ceid=KR:ko" in url:
            if "SK%ED%95%98%EC%9D%B4%EB%8B%89%EC%8A%A4" in url:
                return httpx.Response(
                    200, content=_rss(["SK하이닉스 공장 철회 및 수출규제 우려 급락"])
                )
            if "%EC%82%BC%EC%84%B1%EC%A0%84%EC%9E%90" in url:
                return httpx.Response(
                    200, content=_rss(["삼성전자 어닝서프라이즈 HBM 대규모 수주"])
                )
            return httpx.Response(200, content=_rss(["코스피 보합권 등락"]))
        return httpx.Response(
            200, content=_rss(["Wall Street Rises on Steady Tech Demand Optimism"])
        )

    broker = PaperBroker(initial_cash=100_000_000.0)
    # Hold SK Hynix so bearish news triggers ORDER_SELL
    await broker.place_order(
        OrderRequest(symbol="000660", side=OrderSide.BUY, order_type=OrderType.MARKET, quantity=5)
    )
    # Ensure Samsung Electronics is above SMA20 so regime filter allows news BUY
    sec_list = broker._candles["005930"]
    base_px = sec_list[-2].close
    for i in range(-25, 0):
        sec_list[i] = sec_list[i].model_copy(
            update={"close": base_px * (1.0 + (i + 25) * 0.002), "open": base_px}
        )
    broker._quotes["005930"] = broker._quotes["005930"].model_copy(
        update={"price": sec_list[-1].close}
    )

    intel_client = httpx.AsyncClient(transport=httpx.MockTransport(news_handler))
    intel_svc = GlobalMarketIntelService(http_client=intel_client, enabled=True)
    mgr = MockExperimentManager(
        _mock_settings(), base_dir=tmp_path, broker=broker, intel_service=intel_svc
    )
    try:
        res = await mgr.run_trade_session(
            now_kst=datetime(2026, 12, 10, 9, 20, tzinfo=KST)
        )
    finally:
        await intel_client.aclose()

    sec_act = next(a for a in res["actions"] if a["symbol"] == "005930")
    assert sec_act["action"] == "ORDER_BUY"
    hynix_act = next(a for a in res["actions"] if a["symbol"] == "000660")
    assert hynix_act["action"] == "ORDER_SELL"


def test_experiment_status_endpoint() -> None:
    app = create_app(settings=_mock_settings(), enable_background_ticks=False)
    with TestClient(app) as client:
        resp = client.get("/api/v1/experiment/status")
        assert resp.status_code == 200
        body = resp.json()
        assert body["experiment_id"] == "mock-30d"
        assert body["mock_only"] is True


async def test_report_blob_store_local_cloud_and_api_endpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Verify invalid report_date raises ValueError against path traversal
    local_settings = _mock_settings()
    store_local = ReportBlobStore(local_settings, local_dir=tmp_path)
    with pytest.raises(ValueError, match="Invalid report_date"):
        await store_local.load_snapshot("../secret")

    # Verify review automatically writes public_report.json with 8 evaluations and masked account
    broker = PaperBroker(initial_cash=100_000_000.0)
    mgr = MockExperimentManager(
        local_settings,
        base_dir=tmp_path,
        broker=broker,
        intel_service=GlobalMarketIntelService(enabled=False),
        report_store=store_local,
    )
    rev = await mgr.run_review_and_improve(now_kst=datetime(2026, 12, 10, 15, 45, tzinfo=KST))
    assert rev["publish"]["local_saved"] is True
    assert rev["publish"]["cloud_synced"] is False
    loaded_local = await store_local.load_snapshot()
    assert loaded_local is not None
    assert loaded_local.source == "local_disk"
    assert len(loaded_local.symbol_evaluations) == 8
    assert loaded_local.account.account_label == "키움 모의투자 (KIWOOM_ENV=mock)"
    assert "1234567801" not in loaded_local.model_dump_json()

    # Verify mocked Vercel Blob put_blob / get_blob round-trip
    blob_memory: dict[str, bytes] = {}

    async def fake_put_blob(
        pathname: str,
        body: bytes,
        *,
        access: str,
        content_type: str | None = None,
        add_random_suffix: bool = False,
        allow_overwrite: bool = False,
        cache_control_max_age: int | None = None,
    ) -> SimpleNamespace:
        assert access == "private"
        assert allow_overwrite is True
        blob_memory[pathname] = body
        return SimpleNamespace(pathname=pathname, url=f"https://blob.vercel/{pathname}")

    async def fake_get_blob(pathname: str, *, access: str) -> SimpleNamespace:
        assert access == "private"
        if pathname not in blob_memory:
            raise FileNotFoundError(pathname)
        return SimpleNamespace(body=blob_memory[pathname])

    import vercel.blob as vblob

    monkeypatch.setattr(vblob, "put_blob", fake_put_blob)
    monkeypatch.setattr(vblob, "get_blob", fake_get_blob)

    cloud_settings = Settings(
        broker_mode="paper",
        kiwoom_env="mock",
        live_trading_enabled=False,
        blob_read_write_token="vercel_blob_rw_test_tok",
        blob_store_id="store_test",
    )
    store_cloud = ReportBlobStore(cloud_settings, local_dir=tmp_path / "cloud")
    sample_snap = PublishedReportSnapshot(
        report_date="2026-12-10",
        day_number=1,
        start_date="2026-12-10",
        end_date="2027-01-09",
        account=ReportAccountOverview(total_equity=100_000_000.0, cash=100_000_000.0),
        strategy=ReportStrategySummary(
            strategy="news_catalyst",
            strategy_label="최신 뉴스·수급 주도형",
            learning_window_days=60,
            news_buy_threshold=0.22,
            news_sell_threshold=-0.22,
            news_weight=0.4,
            flow_weight=0.25,
            global_weight=0.2,
            price_weight=0.15,
            stop_loss_atr_mult=2.0,
            trailing_stop_atr_mult=2.5,
            target_volatility_pct=15.0,
            use_regime_filter=True,
            use_global_intel=True,
            use_investor_flow=True,
        ),
        global_intel=GlobalIntelSnapshot(fetched_at="2026-12-10T06:45:00Z"),
        symbol_evaluations=[
            SymbolEvaluationSummary(
                symbol="000660", name="SK하이닉스", price=1_229_000.0, action="SKIP_SELL"
            )
        ],
        report_markdown="# Test Report\n",
    )
    pub_res = await store_cloud.publish_snapshot(sample_snap)
    assert pub_res["cloud_synced"] is True
    assert "reports/latest.json" in blob_memory
    assert "reports/by-date/2026-12-10.json" in blob_memory

    loaded_cloud = await store_cloud.load_snapshot("2026-12-10")
    assert loaded_cloud is not None
    assert loaded_cloud.source == "vercel_blob"
    assert loaded_cloud.symbol_evaluations[0].price == 1_229_000.0

    # Verify FastAPI GET /api/v1/experiment/report endpoint (empty + mocked + validation)
    app = create_app(settings=cloud_settings, enable_background_ticks=False)
    with TestClient(app) as client:
        ok_resp = client.get("/api/v1/experiment/report")
        assert ok_resp.status_code == 200
        assert ok_resp.headers.get("cache-control") == "no-store"
        body = ok_resp.json()
        assert body["available"] is True
        assert body["source"] == "vercel_blob"

        bad_resp = client.get("/api/v1/experiment/report?report_date=bad-date")
        assert bad_resp.status_code == 422

        blob_memory.clear()
        empty_resp = client.get("/api/v1/experiment/report?report_date=2099-01-01")
        assert empty_resp.status_code == 200
        assert empty_resp.json()["available"] is False


async def test_premarket_briefing_and_postmarket_two_part_markdown(tmp_path: Path) -> None:
    broker = PaperBroker(initial_cash=100_000_000.0)
    settings = _mock_settings()
    store = ReportBlobStore(settings, local_dir=tmp_path, cloud_enabled=False)
    mgr = MockExperimentManager(
        settings,
        base_dir=tmp_path,
        broker=broker,
        intel_service=GlobalMarketIntelService(enabled=False),
        report_store=store,
    )

    morning_dt = datetime(2026, 12, 10, 8, 30, tzinfo=KST)
    pre_res = await mgr.run_premarket_briefing(now_kst=morning_dt)
    assert pre_res["status"] == "PREMARKET_BRIEFED"
    assert pre_res["publish"]["local_saved"] is True
    pre_md_path = Path(pre_res["premarket_report_path"])
    daily_md_path = Path(pre_res["report_path"])
    assert pre_md_path.exists()
    assert daily_md_path.exists()
    assert "[1부 · 장 시작 전]" in daily_md_path.read_text(encoding="utf-8")

    snap_morning = await store.load_snapshot()
    assert snap_morning is not None
    assert snap_morning.report_phase == "premarket"
    assert snap_morning.premarket_plan is not None

    # Evening review updates the same daily MD to 2-part format and preserves premarket_plan
    evening_dt = datetime(2026, 12, 10, 15, 45, tzinfo=KST)
    rev_res = await mgr.run_review_and_improve(now_kst=evening_dt)
    assert rev_res["status"] == "REVIEWED"
    combined_md = Path(rev_res["report_path"]).read_text(encoding="utf-8")
    assert "[1부 · 장 시작 전]" in combined_md
    assert "[2부 · 장 마감 후]" in combined_md

    snap_evening = await store.load_snapshot()
    assert snap_evening is not None
    assert snap_evening.report_phase == "postmarket_review"
    assert snap_evening.premarket_plan is not None


async def test_intraday_chase_guard_blocks_marginal_spike(tmp_path: Path) -> None:
    from app.experiment.models import (
        ExperimentConfig,
        PreMarketStockPlan,
        PreMarketStrategyPlan,
    )
    from app.market_intel.models import MacroIndicator, SymbolNewsSummary

    class _SpikeIntel(GlobalMarketIntelService):
        def __init__(self) -> None:
            super().__init__(enabled=False)

        async def get_snapshot(self, *, force_refresh: bool = False) -> GlobalIntelSnapshot:
            return GlobalIntelSnapshot(
                fetched_at="2026-12-10T00:00:00Z",
                regime="NEUTRAL",
                combined_score=0.10,
                buy_size_multiplier=1.0,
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
                    "035420": SymbolNewsSummary(
                        symbol="035420",
                        name="NAVER",
                        sentiment_score=0.35,
                        headline_count=3,
                        bias="BULLISH",
                    )
                },
            )

    broker = PaperBroker(initial_cash=100_000_000.0)
    # Spike NAVER current price +3% above premarket baseline while keeping marginal composite
    morning_px = broker._quotes["035420"].price
    spike_px = round(morning_px * 1.03, 0)
    broker._quotes["035420"] = broker._quotes["035420"].model_copy(update={"price": spike_px})

    settings = _mock_settings()
    store = ReportBlobStore(settings, local_dir=tmp_path, cloud_enabled=False)
    mgr = MockExperimentManager(
        settings,
        base_dir=tmp_path,
        broker=broker,
        intel_service=_SpikeIntel(),
        report_store=store,
    )
    mgr.save_config(
        ExperimentConfig(
            start_date="2026-12-10",
            end_date="2027-01-09",
            symbols=["035420"],
            news_buy_threshold=0.15,
            max_intraday_chase_pct=2.0,
        )
    )
    state = mgr.load_state()
    state.latest_premarket_plan = PreMarketStrategyPlan(
        date="2026-12-10",
        market_stance="SELECTIVE_BUY",
        stance_label="테스트",
        headline_summary="테스트",
        watch_list=[
            PreMarketStockPlan(
                symbol="035420",
                name="NAVER",
                current_price=morning_px,
                category="WATCH",
                composite_score=0.10,
                news_score=0.17,
                flow_score=0.0,
                atr_stop_price=morning_px * 0.9,
                rationale="테스트",
            )
        ],
    )
    mgr.save_state(state)

    res = await mgr.run_trade_session(now_kst=datetime(2026, 12, 10, 9, 55, tzinfo=KST))
    assert res["status"] == "EXECUTED"
    assert res["actions"][0]["action"] == "CHASE_BLOCKED"
    assert "장중 급등 추격 방지" in res["actions"][0]["detail"]


async def test_hourly_trade_passes_preserve_orders_without_stacking_passive_logs(
    tmp_path: Path,
) -> None:
    from app.experiment.models import ExperimentConfig

    broker = PaperBroker(initial_cash=100_000_000.0)
    # Trigger a breakout buy on 005930 and neutral hold on 035420
    c_list = broker._candles["005930"]
    base_close = c_list[-2].close
    for i in range(-25, -1):
        c_list[i] = c_list[i].model_copy(
            update={"close": base_close * (1.0 + (i + 25) * 0.002), "open": base_close}
        )
    breakout_px = round(c_list[-2].close * 1.05, 0)
    c_list[-1] = Candle(
        date=c_list[-1].date,
        open=c_list[-2].close,
        high=breakout_px * 1.01,
        low=c_list[-2].close * 0.99,
        close=breakout_px,
        volume=2_000_000,
    )
    broker._quotes["005930"] = broker._quotes["005930"].model_copy(update={"price": breakout_px})

    settings = _mock_settings()
    store = ReportBlobStore(settings, local_dir=tmp_path, cloud_enabled=False)
    mgr = MockExperimentManager(
        settings,
        base_dir=tmp_path,
        broker=broker,
        intel_service=GlobalMarketIntelService(enabled=False),
        report_store=store,
    )
    mgr.save_config(
        ExperimentConfig(
            start_date="2026-12-10",
            end_date="2027-01-09",
            symbols=["005930", "035420"],
        )
    )

    morning_res = await mgr.run_trade_session(now_kst=datetime(2026, 12, 10, 9, 20, tzinfo=KST))
    assert morning_res["status"] == "EXECUTED"
    assert any(
        a["symbol"] == "005930" and a["action"] == "ORDER_BUY" for a in morning_res["actions"]
    )

    # Hourly follow-up passes at 10:20 and 11:20
    await mgr.run_trade_session(now_kst=datetime(2026, 12, 10, 10, 20, tzinfo=KST))
    await mgr.run_trade_session(now_kst=datetime(2026, 12, 10, 11, 20, tzinfo=KST))

    state = mgr.load_state()
    today_logs = [log for log in state.trade_logs if log.date == "2026-12-10"]
    assert any(log.symbol == "005930" and log.action == "ORDER_BUY" for log in today_logs)
    # Passive logs for 035420 should not stack 3 copies across 3 hourly runs
    assert sum(1 for log in today_logs if log.symbol == "035420" and log.action == "HOLD") <= 1

    snap = await store.load_snapshot("2026-12-10")
    assert snap is not None
    assert any(a.symbol == "005930" and a.action == "ORDER_BUY" for a in snap.today_actions)


async def test_auto_tune_relaxes_threshold_on_neutral_and_avoids_defense_runaway(
    tmp_path: Path,
) -> None:
    from app.market_intel.models import GlobalIntelSnapshot

    class _SeqIntelService:
        def __init__(self, regime: str, score: float) -> None:
            self.regime = regime
            self.score = score

        async def get_snapshot(self, *, force_refresh: bool = False) -> GlobalIntelSnapshot:
            return GlobalIntelSnapshot(
                fetched_at="2026-12-15T06:45:00Z",
                regime=self.regime,  # type: ignore[arg-type]
                combined_score=self.score,
                buy_size_multiplier=0.0 if self.regime == "RISK_OFF" else 1.0,
                tighten_stops=self.regime == "RISK_OFF",
            )

    broker = PaperBroker(initial_cash=100_000_000.0)
    settings = _mock_settings()
    store = ReportBlobStore(settings, local_dir=tmp_path, cloud_enabled=False)
    mgr = MockExperimentManager(
        settings,
        base_dir=tmp_path,
        broker=broker,
        intel_service=_SeqIntelService("RISK_OFF", -0.50),  # type: ignore[arg-type]
        report_store=store,
    )
    mgr.save_config(
        ExperimentConfig(
            start_date="2026-12-14",
            end_date="2027-01-13",
            symbols=["005930", "000660", "035420", "068270"],
            news_buy_threshold=0.20,
            stop_loss_atr_mult=2.0,
            target_volatility_pct=45.0,
        )
    )

    # Day 1: RISK_OFF must NOT mutate persistent news_buy_threshold or stop_loss_atr_mult
    rev1 = await mgr.run_review_and_improve(now_kst=datetime(2026, 12, 14, 15, 45, tzinfo=KST))
    assert rev1["tuning"]["action"] == "KEEP"
    cfg_after_risk_off = mgr.load_or_init_config(datetime(2026, 12, 14, 16, 0, tzinfo=KST))
    assert cfg_after_risk_off.news_buy_threshold == pytest.approx(0.20)
    assert cfg_after_risk_off.stop_loss_atr_mult == pytest.approx(2.0)

    # Simulate 6% drawdown (e.g. peak 106M, current 100M, daily_return=0% in cash):
    # Day 2 fires DEFENSE_TIGHTEN once, Day 3 flat in cash must NOT slash volatility again!
    state = mgr.load_state()
    state.peak_equity = 106_500_000.0
    mgr.save_state(state)
    rev2 = await mgr.run_review_and_improve(now_kst=datetime(2026, 12, 15, 15, 45, tzinfo=KST))
    assert rev2["tuning"]["action"] == "DEFENSE_TIGHTEN"
    cfg_d2 = mgr.load_or_init_config(datetime(2026, 12, 15, 16, 0, tzinfo=KST))
    vol_after_d2 = cfg_d2.target_volatility_pct

    rev3 = await mgr.run_review_and_improve(now_kst=datetime(2026, 12, 16, 15, 45, tzinfo=KST))
    assert rev3["tuning"]["action"] != "DEFENSE_TIGHTEN"
    cfg_d3 = mgr.load_or_init_config(datetime(2026, 12, 16, 16, 0, tzinfo=KST))
    vol_after_d3 = cfg_d3.target_volatility_pct
    assert vol_after_d3 == vol_after_d2

    # Rolling 5-day checkpoint: seed 4 prior post-mortems with consistent MISS_OPPORTUNITY
    # and run Day 5 in NEUTRAL -> triggers TUNE_PARAMS and updates last_calibration_date.
    from app.experiment.models import DailyPostMortem, StockPostMortem

    mgr.intel_service = _SeqIntelService("NEUTRAL", 0.05)  # type: ignore[assignment]
    state = mgr.load_state()
    state.peak_equity = 103_000_000.0
    state.last_calibration_date = "2026-12-13"
    state.post_mortems = [
        DailyPostMortem(
            date=dt,
            day_number=idx,
            overall_grade="C",
            verdict_summary="miss opp",
            hit_rate_pct=50.0,
            stock_reviews=[
                StockPostMortem(
                    symbol="005930",
                    name="삼성전자",
                    planned_category="AVOID_OR_SELL",
                    executed_action="HOLD",
                    planned_price=100_000.0,
                    close_price=103_000.0,
                    intraday_return_pct=3.0,
                    verdict="MISS_OPPORTUNITY",
                    verdict_label="기회손실",
                    expected_composite=-0.20,
                    news_score=-0.30,
                    flow_score=0.40,
                    global_score=-0.20,
                    price_score=0.30,
                    mismatch_cause="test",
                ),
                StockPostMortem(
                    symbol="000660",
                    name="SK하이닉스",
                    planned_category="AVOID_OR_SELL",
                    executed_action="HOLD",
                    planned_price=100_000.0,
                    close_price=102_800.0,
                    intraday_return_pct=2.8,
                    verdict="MISS_OPPORTUNITY",
                    verdict_label="기회손실",
                    expected_composite=-0.18,
                    news_score=-0.25,
                    flow_score=0.35,
                    global_score=-0.18,
                    price_score=0.28,
                    mismatch_cause="test",
                ),
            ],
        )
        for idx, dt in enumerate(
            ("2026-12-14", "2026-12-15", "2026-12-16", "2026-12-17"), start=1
        )
    ]
    mgr.save_state(state)
    cfg = mgr.load_or_init_config(datetime(2026, 12, 18, 15, 45, tzinfo=KST))
    cfg.news_buy_threshold = 0.24
    mgr.save_config(cfg)
    rev5 = await mgr.run_review_and_improve(now_kst=datetime(2026, 12, 18, 15, 45, tzinfo=KST))
    assert rev5["tuning"]["action"] == "TUNE_PARAMS"
    cfg_relaxed = mgr.load_or_init_config(datetime(2026, 12, 18, 16, 0, tzinfo=KST))
    assert cfg_relaxed.news_buy_threshold == pytest.approx(0.22)
    assert mgr.load_state().last_calibration_date == "2026-12-18"


async def test_same_day_stop_loss_blocks_rebuy_and_enforces_min_position_cap(
    tmp_path: Path,
) -> None:
    broker = PaperBroker(initial_cash=100_000_000.0)
    # Trigger strong bullish breakout on 005930
    c_list = broker._candles["005930"]
    base_close = c_list[-2].close
    for i in range(-25, -1):
        c_list[i] = c_list[i].model_copy(
            update={"close": base_close * (1.0 + (i + 25) * 0.002), "open": base_close}
        )
    breakout_px = round(c_list[-2].close * 1.05, 0)
    c_list[-1] = Candle(
        date=c_list[-1].date,
        open=c_list[-2].close,
        high=breakout_px * 1.01,
        low=c_list[-2].close * 0.99,
        close=breakout_px,
        volume=2_000_000,
    )
    broker._quotes["005930"] = broker._quotes["005930"].model_copy(update={"price": breakout_px})

    settings = _mock_settings()  # max_position_weight_pct = 40.0
    store = ReportBlobStore(settings, local_dir=tmp_path, cloud_enabled=False)
    mgr = MockExperimentManager(
        settings,
        base_dir=tmp_path,
        broker=broker,
        intel_service=GlobalMarketIntelService(enabled=False),
        report_store=store,
    )
    cfg = ExperimentConfig(
        start_date="2026-12-10",
        end_date="2027-01-09",
        symbols=["005930"],
        per_symbol_max_weight_pct=18.0,
    )
    mgr.save_config(cfg)

    # RiskManager must enforce the tighter 18% cap (not 40% from settings)
    risk = mgr._build_risk_manager(cfg)
    assert risk.status().max_position_weight_pct == pytest.approx(18.0)

    # Seed same-day stop-loss key -> subsequent intraday buy attempt is blocked
    st = mgr.load_state()
    st.executed_order_keys.append("2026-12-10:005930:SELL")
    mgr.save_state(st)

    res = await mgr.run_trade_session(now_kst=datetime(2026, 12, 10, 11, 20, tzinfo=KST))
    assert res["actions"][0]["action"] == "SKIP_STOPPED_TODAY"


async def test_eod_entry_cutoff_blocks_late_buys_before_flatten(tmp_path: Path) -> None:
    broker = PaperBroker(initial_cash=100_000_000.0)
    c_list = broker._candles["005930"]
    base_close = c_list[-2].close
    for i in range(-25, -1):
        c_list[i] = c_list[i].model_copy(
            update={"close": base_close * (1.0 + (i + 25) * 0.002), "open": base_close}
        )
    breakout_px = round(c_list[-2].close * 1.05, 0)
    c_list[-1] = Candle(
        date=c_list[-1].date,
        open=c_list[-2].close,
        high=breakout_px * 1.01,
        low=c_list[-2].close * 0.99,
        close=breakout_px,
        volume=2_000_000,
    )
    broker._quotes["005930"] = broker._quotes["005930"].model_copy(update={"price": breakout_px})

    settings = _mock_settings()
    store = ReportBlobStore(settings, local_dir=tmp_path, cloud_enabled=False)
    mgr = MockExperimentManager(
        settings,
        base_dir=tmp_path,
        broker=broker,
        intel_service=GlobalMarketIntelService(enabled=False),
        report_store=store,
    )
    mgr.save_config(
        ExperimentConfig(
            start_date="2026-12-10",
            end_date="2027-01-09",
            symbols=["005930"],
            eod_flatten=True,
            eod_entry_cutoff_hhmm="13:30",
            eod_flatten_hhmm="15:05",
        )
    )
    late_buy_res = await mgr.run_trade_session(
        now_kst=datetime(2026, 12, 10, 14, 20, tzinfo=KST)
    )
    assert late_buy_res["actions"][0]["action"] == "EOD_CUTOFF_SKIP"


async def test_intraday_chase_guard_default_blocks_1_96_pct_spike(tmp_path: Path) -> None:
    from app.experiment.models import PreMarketStockPlan, PreMarketStrategyPlan
    from app.market_intel.models import MacroIndicator, SymbolNewsSummary

    class _ControlledIntel(GlobalMarketIntelService):
        def __init__(self, news_sent: float) -> None:
            super().__init__(enabled=False)
            self._news_sent = news_sent

        async def get_snapshot(self, *, force_refresh: bool = False) -> GlobalIntelSnapshot:
            return GlobalIntelSnapshot(
                fetched_at="2026-12-18T01:20:00Z",
                regime="NEUTRAL",
                combined_score=0.10,
                buy_size_multiplier=1.0,
                macro_indicators=[
                    MacroIndicator(
                        symbol="^GSPC",
                        name="S&P 500",
                        price=7000.0,
                        change_1d_pct=0.2,
                        change_5d_pct=0.5,
                    )
                ],
                symbol_news={
                    "000660": SymbolNewsSummary(
                        symbol="000660",
                        name="SK하이닉스",
                        sentiment_score=self._news_sent,
                        headline_count=3,
                        bias="BULLISH",
                    )
                },
            )

    cfg = ExperimentConfig(
        start_date="2026-12-14",
        end_date="2027-01-13",
        symbols=["000660"],
        news_buy_threshold=0.18,
    )
    assert cfg.max_intraday_chase_pct == pytest.approx(1.5)

    def _setup_broker() -> tuple[PaperBroker, float]:
        b = PaperBroker(initial_cash=100_000_000.0)
        c_list = b._candles["000660"]
        base_close = c_list[-2].close
        for i in range(-25, 0):
            c_list[i] = c_list[i].model_copy(
                update={"close": base_close * (1.0 + (i + 25) * 0.002), "open": base_close}
            )
        m_px = c_list[-1].close
        # +1.96% intraday spike (mirrors 2026-12-18 SK Hynix 1,224,000 -> 1,248,000)
        spike_px = round(m_px * 1.0196, 0)
        b._quotes["000660"] = b._quotes["000660"].model_copy(update={"price": spike_px})
        return b, m_px

    # Marginal composite (+0.20..+0.28 < buy_thr + 0.12 = 0.30) must be CHASE_BLOCKED
    broker1, morning_px1 = _setup_broker()
    settings = _mock_settings()
    mgr1 = MockExperimentManager(
        settings,
        base_dir=tmp_path / "marginal",
        broker=broker1,
        intel_service=_ControlledIntel(0.35),
        report_store=ReportBlobStore(
            settings, local_dir=tmp_path / "marginal", cloud_enabled=False
        ),
    )
    mgr1.save_config(cfg)
    st1 = mgr1.load_state()
    st1.latest_premarket_plan = PreMarketStrategyPlan(
        date="2026-12-18",
        market_stance="CAUTIOUS_WATCH",
        stance_label="테스트",
        headline_summary="테스트",
        watch_list=[
            PreMarketStockPlan(
                symbol="000660",
                name="SK하이닉스",
                current_price=morning_px1,
                category="WATCH",
                composite_score=0.10,
                news_score=0.15,
                flow_score=0.0,
                atr_stop_price=morning_px1 * 0.9,
                rationale="테스트",
            )
        ],
    )
    mgr1.save_state(st1)
    res1 = await mgr1.run_trade_session(now_kst=datetime(2026, 12, 18, 10, 20, tzinfo=KST))
    assert res1["actions"][0]["action"] == "CHASE_BLOCKED"

    # High conviction (>= buy_thr + 0.12) is allowed through the chase guard
    broker2, morning_px2 = _setup_broker()
    mgr2 = MockExperimentManager(
        settings,
        base_dir=tmp_path / "conviction",
        broker=broker2,
        intel_service=_ControlledIntel(0.95),
        report_store=ReportBlobStore(
            settings, local_dir=tmp_path / "conviction", cloud_enabled=False
        ),
    )
    mgr2.save_config(cfg)
    st2 = mgr2.load_state()
    st2.latest_premarket_plan = PreMarketStrategyPlan(
        date="2026-12-18",
        market_stance="SELECTIVE_BUY",
        stance_label="테스트",
        headline_summary="테스트",
        buy_candidates=[
            PreMarketStockPlan(
                symbol="000660",
                name="SK하이닉스",
                current_price=morning_px2,
                category="BUY_CANDIDATE",
                composite_score=0.40,
                news_score=0.95,
                flow_score=0.0,
                atr_stop_price=morning_px2 * 0.9,
                rationale="테스트",
            )
        ],
    )
    mgr2.save_state(st2)
    res2 = await mgr2.run_trade_session(now_kst=datetime(2026, 12, 18, 10, 20, tzinfo=KST))
    assert res2["actions"][0]["action"] == "ORDER_BUY"


async def test_risk_on_bonus_multiplier_clamps_to_position_weight_cap(tmp_path: Path) -> None:
    from app.market_intel.models import MacroIndicator, SymbolNewsSummary

    class _RiskOnIntel(GlobalMarketIntelService):
        def __init__(self) -> None:
            super().__init__(enabled=False)

        async def get_snapshot(self, *, force_refresh: bool = False) -> GlobalIntelSnapshot:
            return GlobalIntelSnapshot(
                fetched_at="2026-12-21T05:12:00Z",
                regime="RISK_ON",
                combined_score=0.35,
                buy_size_multiplier=1.15,
                macro_indicators=[
                    MacroIndicator(
                        symbol="^GSPC",
                        name="S&P 500",
                        price=7050.0,
                        change_1d_pct=0.9,
                        change_5d_pct=1.8,
                    )
                ],
                symbol_news={
                    "000270": SymbolNewsSummary(
                        symbol="000270",
                        name="기아",
                        sentiment_score=0.50,
                        headline_count=3,
                        bias="BULLISH",
                    )
                },
            )

    broker = PaperBroker(initial_cash=100_000_000.0)
    c_list = broker._candles["000270"]
    base_close = c_list[-2].close
    for i in range(-25, 0):
        c_list[i] = c_list[i].model_copy(
            update={"close": base_close * (1.0 + (i + 25) * 0.002), "open": base_close}
        )
    ref_px = c_list[-1].close
    broker._quotes["000270"] = broker._quotes["000270"].model_copy(update={"price": ref_px})

    settings = _mock_settings().model_copy(
        update={
            "max_position_weight_pct": 25.0,
            "max_single_order_krw": 35_000_000.0,
        }
    )
    mgr = MockExperimentManager(
        settings,
        base_dir=tmp_path,
        broker=broker,
        intel_service=_RiskOnIntel(),
        report_store=ReportBlobStore(settings, local_dir=tmp_path, cloud_enabled=False),
    )
    mgr.save_config(
        ExperimentConfig(
            start_date="2026-12-14",
            end_date="2027-01-13",
            symbols=["000270"],
            per_symbol_max_weight_pct=25.0,
            target_volatility_pct=100.0,
            max_single_order_krw=35_000_000.0,
        )
    )
    res = await mgr.run_trade_session(now_kst=datetime(2026, 12, 21, 10, 20, tzinfo=KST))
    action = res["actions"][0]
    assert action["action"] == "ORDER_BUY"
    assert action["quantity"] > 0
    account = await broker.get_account_summary()
    pos = next(p for p in account.positions if p.symbol == "000270")
    assert (pos.market_value / account.total_equity) * 100.0 <= 25.0

