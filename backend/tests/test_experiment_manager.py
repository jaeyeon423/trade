from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi.testclient import TestClient

from app.broker.paper_broker import PaperBroker
from app.config import LiveTradingDisabledError, Settings
from app.experiment.manager import MockExperimentManager, assert_mock_only
from app.main import create_app
from app.market_intel.service import GlobalMarketIntelService
from app.models.schemas import Candle, OrderRequest, OrderSide, OrderType, StrategyName

KST = ZoneInfo("Asia/Seoul")


def _mock_settings() -> Settings:
    return Settings(
        broker_mode="paper",
        kiwoom_env="mock",
        live_trading_enabled=False,
        initial_paper_cash=100_000_000.0,
        max_single_order_krw=10_000_000.0,
        max_daily_loss_pct=3.0,
        max_position_weight_pct=40.0,
    )


def test_assert_mock_only_blocks_live_environment() -> None:
    with pytest.raises(LiveTradingDisabledError):
        assert_mock_only(Settings(kiwoom_env="live", live_trading_enabled=False))
    with pytest.raises(LiveTradingDisabledError):
        assert_mock_only(Settings(kiwoom_env="live", live_trading_enabled=True))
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
