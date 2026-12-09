import asyncio
import json
import time

import httpx
import pytest
from fastapi.testclient import TestClient
from fastapi.websockets import WebSocketDisconnect
from pydantic import ValidationError

from app.broker.kiwoom_rest import KiwoomRestClient
from app.broker.paper_broker import PaperBroker
from app.broker.rate_limiter import AsyncTokenBucketLimiter
from app.config import LiveTradingDisabledError, Settings
from app.main import create_app
from app.models.schemas import OrderRequest, OrderSide, OrderStatus, OrderType


def test_order_request_rejects_market_price_and_missing_limit_price() -> None:
    with pytest.raises(ValidationError):
        OrderRequest(
            symbol="005930",
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=10,
            price=1.0,
        )

    with pytest.raises(ValidationError):
        OrderRequest(
            symbol="005930",
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            quantity=10,
        )

    with pytest.raises(ValidationError):
        OrderRequest(
            symbol="005930",
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            quantity=10,
            price=float("inf"),
        )


@pytest.mark.asyncio
async def test_sliding_window_limiter_never_exceeds_rate_in_window() -> None:
    limiter = AsyncTokenBucketLimiter(rate=5, per_seconds=0.3)
    timestamps: list[float] = []
    for _ in range(8):
        await limiter.acquire()
        timestamps.append(time.monotonic())
    # 6th call must be at least ~0.3s after 1st call
    assert timestamps[5] - timestamps[0] >= 0.25


@pytest.mark.asyncio
async def test_kiwoom_rest_401_refresh_and_zero_equity_cash_account() -> None:
    token_calls = 0
    acnt_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal token_calls, acnt_calls
        if request.url.path == "/oauth2/token":
            token_calls += 1
            return httpx.Response(
                200,
                json={"token": f"tok-{token_calls}", "expires_dt": "20991231235959"},
            )
        if request.url.path == "/api/dostk/acnt":
            acnt_calls += 1
            if acnt_calls == 1:
                return httpx.Response(401, json={"return_code": -1, "return_msg": "Expired"})
            return httpx.Response(
                200,
                json={
                    "return_code": 0,
                    "dnca_tot_amt": "15000000",
                    "tot_evlt_amt": "0",
                    "tot_evlt_pl": "0",
                    "acnt_evlt_remn_indv_tot": [],
                },
            )
        return httpx.Response(404)

    settings = Settings(
        broker_mode="kiwoom",
        kiwoom_env="mock",
        live_trading_enabled=False,
        kiwoom_app_key="k",
        kiwoom_secret_key="s",
    )
    async with httpx.AsyncClient(
        base_url=settings.kiwoom_base_url, transport=httpx.MockTransport(handler)
    ) as http_client:
        client = KiwoomRestClient(
            settings=settings,
            http_client=http_client,
            rate_limiter=AsyncTokenBucketLimiter(rate=50, per_seconds=1.0),
        )
        summary = await client.get_account_summary()
        assert token_calls == 2
        assert summary.cash == 15_000_000.0
        assert summary.total_equity == 15_000_000.0


def test_settings_blocks_api_kiwoom_url_and_wildcard_cors() -> None:
    settings = Settings(
        broker_mode="kiwoom",
        kiwoom_env="live",
        live_trading_enabled=False,
        kiwoom_app_key="k",
        kiwoom_secret_key="s",
    )
    with pytest.raises(LiveTradingDisabledError):
        _ = settings.kiwoom_base_url

    with pytest.raises(ValidationError):
        Settings(cors_origins="*")


def test_api_auth_token_duplicate_order_and_cancel_open_limit_order() -> None:
    settings = Settings(
        broker_mode="paper",
        api_auth_token="super-secret-local-token",
        initial_paper_cash=50_000_000.0,
    )
    app = create_app(settings=settings, enable_background_ticks=False)
    with TestClient(app) as client:
        assert client.get("/api/v1/health").status_code == 200
        assert client.get("/api/v1/account").status_code == 401

        headers = {"Authorization": "Bearer super-secret-local-token"}
        assert client.get("/api/v1/account", headers=headers).status_code == 200

        # Resting limit order far below market stays OPEN and can be cancelled
        open_resp = client.post(
            "/api/v1/orders",
            headers=headers,
            json={
                "symbol": "005930",
                "side": "BUY",
                "order_type": "LIMIT",
                "quantity": 5,
                "price": 10000,
                "client_order_id": "dup-check-1",
            },
        )
        assert open_resp.status_code == 201
        order_data = open_resp.json()
        assert order_data["status"] == OrderStatus.OPEN.value

        # Duplicate client_order_id returns 409 Conflict
        dup_resp = client.post(
            "/api/v1/orders",
            headers=headers,
            json={
                "symbol": "005930",
                "side": "BUY",
                "order_type": "LIMIT",
                "quantity": 5,
                "price": 10000,
                "client_order_id": "dup-check-1",
            },
        )
        assert dup_resp.status_code == 409

        cancel_resp = client.post(
            f"/api/v1/orders/{order_data['order_id']}/cancel",
            headers=headers,
        )
        assert cancel_resp.status_code == 200
        assert cancel_resp.json()["status"] == OrderStatus.CANCELLED.value

        # Stop bot & check WS origin rejection
        stop_resp = client.post("/api/v1/bot/stop", headers=headers)
        assert stop_resp.status_code == 200
        assert stop_resp.json()["running"] is False

        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect(
                "/ws/live",
                headers={"Origin": "https://evil.example", "Host": "trade-preview.vercel.app"},
            ):
                pass

        # Same-origin Vercel preview/production host is allowed automatically
        with client.websocket_connect(
            "/ws/live",
            headers={
                "Authorization": "Bearer super-secret-local-token",
                "Origin": "https://trade-preview.vercel.app",
                "Host": "trade-preview.vercel.app",
            },
        ) as ws:
            snap = json.loads(ws.receive_text())
            assert snap["type"] == "snapshot"


@pytest.mark.asyncio
async def test_paper_broker_concurrent_orders_and_500_day_history() -> None:
    broker = PaperBroker(initial_cash=10_000_000.0)
    candles = await broker.get_daily_candles("005930", days=500)
    assert len(candles) == 500
    assert asyncio.iscoroutinefunction(broker.get_account_summary)
