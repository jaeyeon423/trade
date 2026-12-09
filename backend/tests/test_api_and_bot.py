from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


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
