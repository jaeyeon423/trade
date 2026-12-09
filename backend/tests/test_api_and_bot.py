import json

import httpx
import numpy as np
import pandas as pd
from fastapi.testclient import TestClient

from app.broker.paper_broker import PaperBroker
from app.config import Settings
from app.engine.auto_trader import AutoTrader
from app.main import create_app
from app.models.schemas import (
    BotStartRequest,
    Candle,
    OrderRequest,
    OrderSide,
    OrderType,
    StrategyName,
)
from app.risk.manager import RiskManager


def _make_client() -> TestClient:
    settings = Settings(
        broker_mode="paper",
        kiwoom_env="mock",
        live_trading_enabled=False,
        initial_paper_cash=50_000_000.0,
        max_single_order_krw=5_000_000.0,
        max_daily_loss_pct=3.0,
        max_position_weight_pct=40.0,
    )
    app = create_app(settings=settings, enable_background_ticks=False)
    return TestClient(app)


def test_health_symbols_account_and_chart_endpoints() -> None:
    with _make_client() as client:
        health = client.get("/api/v1/health")
        assert health.status_code == 200
        assert health.json()["status"] == "ok"
        assert health.json()["broker_mode"] == "paper"
        assert health.json()["kill_switch_active"] is False

        symbols = client.get("/api/v1/symbols")
        assert symbols.status_code == 200
        sym_list = symbols.json()
        assert any(item["symbol"] == "005930" for item in sym_list)

        account = client.get("/api/v1/account")
        assert account.status_code == 200
        assert account.json()["cash"] == 50_000_000.0

        chart = client.get("/api/v1/chart/005930?days=90")
        assert chart.status_code == 200
        candles = chart.json()
        assert len(candles) == 90
        assert "sma20" in candles[-1]
        assert "rsi14" in candles[-1]

        bad_chart = client.get("/api/v1/chart/BAD?days=90")
        assert bad_chart.status_code == 422


def test_manual_orders_bot_and_kill_switch_lifecycle() -> None:
    with _make_client() as client:
        # Submit valid manual buy order
        buy_resp = client.post(
            "/api/v1/orders",
            json={
                "symbol": "005930",
                "side": "BUY",
                "order_type": "MARKET",
                "quantity": 5,
            },
        )
        assert buy_resp.status_code == 201
        assert buy_resp.json()["status"] == "FILLED"

        # Risk limit violation returns 400
        too_big = client.post(
            "/api/v1/orders",
            json={
                "symbol": "005930",
                "side": "BUY",
                "order_type": "LIMIT",
                "quantity": 200,
                "price": 75000,
            },
        )
        assert too_big.status_code == 400

        orders_resp = client.get("/api/v1/orders")
        assert orders_resp.status_code == 200
        assert len(orders_resp.json()) == 1

        # Start Auto-Bot and evaluate once
        start_resp = client.post(
            "/api/v1/bot/start",
            json={
                "strategy": "sma_crossover",
                "symbols": ["005930", "000660"],
                "order_qty": 2,
                "short_window": 5,
                "long_window": 20,
            },
        )
        assert start_resp.status_code == 200
        assert start_resp.json()["running"] is True

        eval_resp = client.post("/api/v1/bot/evaluate-once")
        assert eval_resp.status_code == 200
        assert len(eval_resp.json()["recent_events"]) >= 2

        # Engage Kill-Switch: stops running bot and blocks orders with 403
        ks_resp = client.post(
            "/api/v1/risk/kill-switch",
            json={"active": True, "reason": "Manual emergency stop"},
        )
        assert ks_resp.status_code == 200
        assert ks_resp.json()["kill_switch_active"] is True

        bot_status = client.get("/api/v1/bot/status")
        assert bot_status.status_code == 200
        assert bot_status.json()["running"] is False

        blocked_order = client.post(
            "/api/v1/orders",
            json={
                "symbol": "005930",
                "side": "BUY",
                "order_type": "MARKET",
                "quantity": 1,
            },
        )
        assert blocked_order.status_code == 403


def test_backtest_endpoint_and_live_websocket_snapshot() -> None:
    with _make_client() as client:
        bt_resp = client.post(
            "/api/v1/backtest",
            json={
                "symbol": "005930",
                "strategy": "rsi_mean_reversion",
                "days": 150,
                "initial_capital": 10_000_000,
                "rsi_period": 14,
                "rsi_oversold": 35,
                "rsi_overbought": 65,
            },
        )
        assert bt_resp.status_code == 200
        bt_data = bt_resp.json()
        assert bt_data["symbol"] == "005930"
        assert len(bt_data["equity_curve"]) == 150

        with client.websocket_connect("/ws/live") as ws:
            msg = ws.receive_json()
            assert msg["type"] == "snapshot"
            assert "quotes" in msg
            assert "account" in msg
            assert "bot" in msg
            assert "risk" in msg


def test_walk_forward_compare_and_bot_defense_endpoints() -> None:
    with _make_client() as client:
        wf_resp = client.post(
            "/api/v1/backtest/walk-forward",
            json={
                "symbol": "005930",
                "strategy": "volatility_breakout",
                "days": 240,
                "n_splits": 3,
                "use_regime_filter": True,
                "stop_loss_atr_mult": 2.0,
                "trailing_stop_atr_mult": 2.5,
                "target_volatility_pct": 15.0,
            },
        )
        assert wf_resp.status_code == 200
        wf_data = wf_resp.json()
        assert wf_data["n_splits"] == 3
        assert len(wf_data["folds"]) == 3
        assert wf_data["overfit_risk"] in {"LOW", "MODERATE", "HIGH"}

        cmp_resp = client.post(
            "/api/v1/backtest/compare",
            json={
                "symbol": "005930",
                "days": 240,
                "use_regime_filter": True,
                "stop_loss_atr_mult": 2.0,
                "trailing_stop_atr_mult": 2.5,
                "target_volatility_pct": 15.0,
            },
        )
        assert cmp_resp.status_code == 200
        cmp_data = cmp_resp.json()
        assert len(cmp_data["entries"]) == 4
        assert cmp_data["recommended_strategy"] in {
            "volatility_breakout",
            "dual_momentum",
            "sma_crossover",
            "rsi_mean_reversion",
        }

        bot_resp = client.post(
            "/api/v1/bot/start",
            json={
                "strategy": "volatility_breakout",
                "symbols": ["005930", "000660"],
                "order_qty": 3,
                "use_regime_filter": True,
                "stop_loss_atr_mult": 2.0,
                "trailing_stop_atr_mult": 2.5,
                "target_volatility_pct": 15.0,
            },
        )
        assert bot_resp.status_code == 200
        bot_json = bot_resp.json()
        assert bot_json["strategy"] == "volatility_breakout"
        assert bot_json["use_regime_filter"] is True
        assert bot_json["stop_loss_atr_mult"] == 2.0

        eval_resp = client.post("/api/v1/bot/evaluate-once")
        assert eval_resp.status_code == 200
        assert len(eval_resp.json()["recent_events"]) >= 2


async def test_autotrader_stop_loss_and_regime_block_live_paths() -> None:
    broker = PaperBroker(initial_cash=50_000_000.0)
    risk = RiskManager(
        max_single_order_krw=5_000_000.0,
        max_daily_loss_pct=3.0,
        max_position_weight_pct=40.0,
    )
    trader = AutoTrader(broker, risk)

    # Buy 10 shares of 005930, then drop latest price well below ATR stop-loss
    await broker.place_order(
        OrderRequest(symbol="005930", side=OrderSide.BUY, order_type=OrderType.MARKET, quantity=10)
    )
    candles = broker._candles["005930"]
    last_close = candles[-1].close
    crash_close = round(last_close * 0.75, 0)
    candles[-1] = Candle(
        date=candles[-1].date,
        open=last_close,
        high=last_close,
        low=crash_close,
        close=crash_close,
        volume=candles[-1].volume,
    )
    broker._quotes["005930"] = broker._quotes["005930"].model_copy(update={"price": crash_close})

    trader._config = BotStartRequest(
        strategy=StrategyName.VOLATILITY_BREAKOUT,
        symbols=["005930"],
        order_qty=5,
        stop_loss_atr_mult=1.5,
        trailing_stop_atr_mult=2.0,
        use_regime_filter=True,
    )
    status_after_stop = await trader.evaluate_once()
    assert status_after_stop.recent_events[0].action in {"STOP_LOSS", "TRAILING_STOP"}
    acc = await broker.get_account_summary()
    assert all(p.symbol != "005930" for p in acc.positions)

    # Verify regime filter suppresses BUY when strategy emits 1 (oversold bounce) below SMA60
    dates = pd.bdate_range("2026-01-01", periods=90).strftime("%Y-%m-%d")
    down = np.linspace(100_000.0, 50_000.0, 90)
    down[-1] = 56_000.0
    broker._candles["000660"] = [
        Candle(
            date=str(dt),
            open=float(p),
            high=float(p * 1.01),
            low=float(p * 0.99),
            close=float(p),
            volume=500_000,
        )
        for dt, p in zip(dates, down, strict=True)
    ]
    trader._config = BotStartRequest(
        strategy=StrategyName.RSI_MEAN_REVERSION,
        symbols=["000660"],
        order_qty=2,
        rsi_period=14,
        rsi_oversold=25.0,
        rsi_overbought=70.0,
        trend_ma_window=60,
        use_regime_filter=True,
    )
    status_after_regime = await trader.evaluate_once()
    assert status_after_regime.recent_events[0].action == "REGIME_BLOCKED"


async def test_paper_broker_live_yahoo_krx_sync_cache_and_fallback() -> None:
    call_count = 0

    def _yahoo_chart_payload(
        prices: list[float],
        *,
        market_price: float | None = None,
        duplicate_last: bool = False,
    ) -> bytes:
        # 2026-12-08 00:00 UTC (09:00 KST) and consecutive days
        base_ts = 1_796_688_000
        timestamps = [base_ts + i * 86_400 for i in range(len(prices))]
        opens = [p * 0.995 for p in prices]
        highs = [p * 1.01 for p in prices]
        lows = [p * 0.99 for p in prices]
        closes = list(prices)
        vols = [1_500_000 + i * 10_000 for i in range(len(prices))]
        if duplicate_last:
            timestamps.append(timestamps[-1] + 3600)
            opens.append(opens[-1])
            highs.append(highs[-1])
            lows.append(lows[-1])
            closes.append(closes[-1])
            vols.append(vols[-1] + 50_000)

        return json.dumps(
            {
                "chart": {
                    "result": [
                        {
                            "meta": {"regularMarketPrice": market_price or prices[-1]},
                            "timestamp": timestamps,
                            "indicators": {
                                "quote": [
                                    {
                                        "open": opens,
                                        "high": highs,
                                        "low": lows,
                                        "close": closes,
                                        "volume": vols,
                                    }
                                ]
                            },
                        }
                    ]
                }
            }
        ).encode("utf-8")

    hynix_series = [1_200_000.0 + i * 5_000.0 for i in range(11)] + [1_270_000.0, 1_229_000.0]

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        url = str(request.url)
        if "000660.KS" in url:
            return httpx.Response(
                200,
                content=_yahoo_chart_payload(
                    hynix_series, market_price=1_229_000.0, duplicate_last=True
                ),
            )
        if "005930.KS" in url:
            return httpx.Response(
                200,
                content=_yahoo_chart_payload(
                    [170_000.0 + i * 1_000.0 for i in range(11)] + [185_000.0, 182_400.0],
                    market_price=182_400.0,
                ),
            )
        if "999999.KS" in url:
            return httpx.Response(404, text="Not Found")
        if "999999.KQ" in url:
            return httpx.Response(
                200,
                content=_yahoo_chart_payload(
                    [15_000.0 + i * 100.0 for i in range(12)],
                    market_price=16_100.0,
                ),
            )
        return httpx.Response(
            200,
            content=_yahoo_chart_payload([100_000.0 + i * 500.0 for i in range(12)]),
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    broker = PaperBroker(
        initial_cash=50_000_000.0,
        enable_live_quotes=True,
        http_client=client,
        quote_ttl_seconds=60.0,
        candle_ttl_seconds=300.0,
    )
    try:
        symbols1 = await broker.refresh_watchlist_quotes()
        calls_after_first = call_count
        assert calls_after_first == 8

        hynix = next(s for s in symbols1 if s.symbol == "000660")
        assert hynix.quote.price == 1_229_000.0
        assert hynix.quote.change == -41_000.0
        assert hynix.quote.change_pct == round(-41_000.0 / 1_270_000.0 * 100.0, 2)

        sec = next(s for s in symbols1 if s.symbol == "005930")
        assert sec.quote.price == 182_400.0

        # Second call within TTL must hit cache cleanly with 0 network calls
        await broker.refresh_watchlist_quotes()
        assert call_count == calls_after_first

        # Candle fetch deduplicates dates and serves 000660 + KOSDAQ .KQ fallback
        hynix_candles = await broker.get_daily_candles("000660", days=30)
        assert len(hynix_candles) == len(hynix_series)
        assert hynix_candles[-1].close == 1_229_000.0

        kq_candles = await broker.get_daily_candles("999999", days=30)
        assert len(kq_candles) == 12
        assert broker.get_quote("999999").price == 16_100.0
    finally:
        await client.aclose()

    # Outage fallback preserves deterministic offline quotes without raising
    err_client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _req: httpx.Response(503, text="down"))
    )
    err_broker = PaperBroker(
        initial_cash=50_000_000.0,
        enable_live_quotes=True,
        http_client=err_client,
    )
    try:
        fallback_syms = await err_broker.refresh_watchlist_quotes()
        assert len(fallback_syms) == 8
        assert fallback_syms[0].quote.price > 0
    finally:
        await err_client.aclose()
