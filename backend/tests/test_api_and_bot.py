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
