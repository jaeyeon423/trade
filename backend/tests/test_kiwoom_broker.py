import asyncio
import json
import time

import httpx
import pytest

from app.broker.base import InsufficientFundsError, InsufficientSharesError
from app.broker.kiwoom_rest import KiwoomRestClient
from app.broker.kiwoom_ws import KiwoomWebSocketClient
from app.broker.paper_broker import PaperBroker
from app.broker.rate_limiter import AsyncTokenBucketLimiter
from app.config import LiveTradingDisabledError, Settings
from app.models.schemas import OrderRequest, OrderSide, OrderStatus, OrderType


@pytest.mark.asyncio
async def test_rate_limiter_throttles_above_five_requests_per_second() -> None:
    limiter = AsyncTokenBucketLimiter(rate=5, per_seconds=1.0)
    start = time.monotonic()
    for _ in range(7):
        await limiter.acquire()
    elapsed = time.monotonic() - start
    # First 5 tokens are immediate; 6th & 7th require ~0.4s replenishment at 5/sec
    assert elapsed >= 0.32


def test_live_safety_lock_blocks_single_flag_live_config() -> None:
    settings = Settings(
        broker_mode="kiwoom",
        kiwoom_env="live",
        live_trading_enabled=False,
        kiwoom_app_key="synthetic-key",
        kiwoom_secret_key="synthetic-secret",
        kiwoom_account_no="1234567801",
    )
    with pytest.raises(LiveTradingDisabledError):
        KiwoomRestClient(settings=settings)


def test_mock_env_selects_kiwoom_mock_domain() -> None:
    settings = Settings(
        broker_mode="kiwoom",
        kiwoom_env="mock",
        live_trading_enabled=False,
        kiwoom_app_key="synthetic-key",
        kiwoom_secret_key="synthetic-secret",
        kiwoom_account_no="1234567801",
    )
    assert settings.kiwoom_base_url == "https://mockapi.kiwoom.com"
    assert settings.kiwoom_ws_url == "wss://mockapi.kiwoom.com:10000/api/websocket"


@pytest.mark.asyncio
async def test_kiwoom_rest_oauth_caching_and_tr_requests() -> None:
    recorded_requests: list[tuple[str, dict[str, str], dict[str, object]]] = []
    token_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal token_calls
        payload = json.loads(request.content.decode("utf-8")) if request.content else {}
        headers = {k.lower(): v for k, v in request.headers.items()}
        recorded_requests.append((request.url.path, headers, payload))

        if request.url.path == "/oauth2/token":
            token_calls += 1
            return httpx.Response(
                200,
                json={"token": "mock-bearer-token", "expires_dt": "20991231235959"},
            )

        api_id = headers.get("api-id")
        if request.url.path == "/api/dostk/ordr" and api_id in {"kt10000", "kt10001"}:
            return httpx.Response(
                200,
                json={"return_code": 0, "return_msg": "OK", "ord_no": "KWM-0001"},
            )
        if request.url.path == "/api/dostk/ordr" and api_id == "kt10003":
            return httpx.Response(
                200,
                json={"return_code": 0, "return_msg": "CANCELLED", "ord_no": "KWM-0001"},
            )
        if request.url.path == "/api/dostk/acnt" and api_id == "kt00018":
            return httpx.Response(
                200,
                json={
                    "return_code": 0,
                    "dnca_tot_amt": "42000000",
                    "tot_evlt_amt": "50500000",
                    "tot_evlt_pl": "500000",
                    "acnt_evlt_remn_indv_tot": [
                        {
                            "stk_cd": "005930",
                            "stk_nm": "삼성전자",
                            "rmnd_qty": "100",
                            "pur_pric": "80000",
                            "cur_prc": "85000",
                            "evltv_prft": "500000",
                            "prft_rt": "6.25",
                        }
                    ],
                },
            )
        if request.url.path == "/api/dostk/chart" and api_id == "ka10081":
            return httpx.Response(
                200,
                json={
                    "return_code": 0,
                    "stk_dt_pole_chart_qry": [
                        {
                            "dt": "20261208",
                            "open_pric": "84000",
                            "high_pric": "85500",
                            "low_pric": "83500",
                            "cur_prc": "85000",
                            "trde_qty": "1200000",
                        },
                        {
                            "dt": "20261207",
                            "open_pric": "83000",
                            "high_pric": "84200",
                            "low_pric": "82800",
                            "cur_prc": "84000",
                            "trde_qty": "950000",
                        },
                    ],
                },
            )
        return httpx.Response(404, json={"return_code": -1, "return_msg": "Unknown TR"})

    settings = Settings(
        broker_mode="kiwoom",
        kiwoom_env="mock",
        live_trading_enabled=False,
        kiwoom_app_key="synthetic-app-key",
        kiwoom_secret_key="synthetic-secret-key",
        kiwoom_account_no="1234567801",
    )
    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(
        base_url=settings.kiwoom_base_url, transport=transport
    ) as http_client:
        client = KiwoomRestClient(
            settings=settings,
            http_client=http_client,
            rate_limiter=AsyncTokenBucketLimiter(rate=50, per_seconds=1.0),
        )
        order = await client.place_order(
            OrderRequest(
                symbol="005930",
                side=OrderSide.BUY,
                order_type=OrderType.LIMIT,
                quantity=10,
                price=72000,
            )
        )
        assert order.order_id == "KWM-0001"
        assert order.status == OrderStatus.OPEN

        cancelled = await client.cancel_order("KWM-0001", symbol="005930", quantity=10)
        assert cancelled.status == OrderStatus.CANCELLED

        summary = await client.get_account_summary()
        assert summary.cash == 42_000_000.0
        assert summary.total_equity == 50_500_000.0
        assert len(summary.positions) == 1
        assert summary.positions[0].symbol == "005930"
        assert summary.positions[0].quantity == 100

        candles = await client.get_daily_candles("005930", days=2)
        assert len(candles) == 2
        assert candles[0].date == "2026-12-07"
        assert candles[1].date == "2026-12-08"
        assert candles[1].close == 85000.0

    # OAuth token fetched only once and cached across all 4 TR calls
    assert token_calls == 1
    order_req = next(
        r
        for r in recorded_requests
        if r[0] == "/api/dostk/ordr" and r[1].get("api-id") == "kt10000"
    )
    assert order_req[1]["authorization"] == "Bearer mock-bearer-token"
    assert order_req[2]["stk_cd"] == "005930"
    assert order_req[2]["ord_qty"] == "10"
    assert order_req[2]["ord_uv"] == "72000"
    assert order_req[2]["trde_tp"] == "0"


def test_kiwoom_websocket_packets_and_symbol_limit() -> None:
    ws_client = KiwoomWebSocketClient(ws_url="wss://mockapi.kiwoom.com:10000/api/websocket")
    login_pkt = ws_client.build_login_packet("mock-token")
    assert login_pkt == {"trnm": "LOGIN", "token": "mock-token"}

    reg_pkt = ws_client.build_register_packet(["005930", "000660"], fids=["0B", "0D"])
    assert reg_pkt["trnm"] == "REG"
    assert reg_pkt["code_list"] == ["005930", "000660"]
    assert reg_pkt["fid_list"] == ["0B", "0D"]

    too_many = [f"{i:06d}" for i in range(201)]
    with pytest.raises(ValueError, match="200"):
        ws_client.build_register_packet(too_many)

    tick = ws_client.parse_tick_message(
        {
            "trnm": "REAL",
            "data": [
                {
                    "item": "005930",
                    "type": "0B",
                    "values": {"10": "75200", "11": "+1200", "12": "+1.62", "13": "4512000"},
                }
            ],
        }
    )
    assert tick is not None
    assert tick.symbol == "005930"
    assert tick.price == 75200.0
    assert tick.change_pct == 1.62
    assert tick.volume == 4512000


@pytest.mark.asyncio
async def test_paper_broker_orders_positions_and_validation() -> None:
    broker = PaperBroker(initial_cash=10_000_000.0, seed=42)

    candles = await broker.get_daily_candles("005930", days=60)
    assert len(candles) == 60
    assert candles[0].date < candles[-1].date

    buy_order = await broker.place_order(
        OrderRequest(
            symbol="005930",
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=10,
        )
    )
    assert buy_order.status == OrderStatus.FILLED
    assert buy_order.filled_price > 0

    account = await broker.get_account_summary()
    assert account.cash < 10_000_000.0
    assert len(account.positions) == 1
    assert account.positions[0].quantity == 10

    sell_order = await broker.place_order(
        OrderRequest(
            symbol="005930",
            side=OrderSide.SELL,
            order_type=OrderType.MARKET,
            quantity=4,
        )
    )
    assert sell_order.status == OrderStatus.FILLED

    account_after = await broker.get_account_summary()
    assert account_after.positions[0].quantity == 6

    with pytest.raises(InsufficientSharesError):
        await broker.place_order(
            OrderRequest(
                symbol="005930",
                side=OrderSide.SELL,
                order_type=OrderType.MARKET,
                quantity=50,
            )
        )

    with pytest.raises(InsufficientFundsError):
        await broker.place_order(
            OrderRequest(
                symbol="005930",
                side=OrderSide.BUY,
                order_type=OrderType.LIMIT,
                quantity=10_000,
                price=100_000,
            )
        )

    # Tick simulation nudges quotes cleanly
    before_quote = broker.get_quote("005930")
    ticks = broker.step_ticks()
    assert any(t.symbol == "005930" for t in ticks)
    assert broker.get_quote("005930").symbol == before_quote.symbol
    assert asyncio.iscoroutinefunction(broker.place_order)


@pytest.mark.asyncio
async def test_kiwoom_rest_live_schema_kt00018_kt00001_and_ka10001() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        headers = {k.lower(): v for k, v in request.headers.items()}
        api_id = headers.get("api-id")
        if request.url.path == "/oauth2/token":
            return httpx.Response(
                200, json={"token": "mock-tok", "expires_dt": "20991231235959"}
            )
        if request.url.path == "/api/dostk/acnt" and api_id == "kt00018":
            return httpx.Response(
                200,
                json={
                    "return_code": 0,
                    "prsm_dpst_aset_amt": "000000100000000",
                    "tot_evlt_amt": "000000000000000",
                    "tot_evlt_pl": "000000000000000",
                    "acnt_evlt_remn_indv_tot": [],
                },
            )
        if request.url.path == "/api/dostk/acnt" and api_id == "kt00001":
            return httpx.Response(
                200,
                json={
                    "return_code": 0,
                    "ord_alow_amt": "000000100000000",
                    "entr": "000000100000000",
                },
            )
        if request.url.path == "/api/dostk/stkinfo" and api_id == "ka10001":
            return httpx.Response(
                200,
                json={
                    "return_code": 0,
                    "stk_cd": "005930",
                    "stk_nm": "삼성전자",
                    "cur_prc": "-182400",
                    "pred_pre": "-4600",
                    "flu_rt": "-2.46",
                    "trde_qty": "11748076",
                },
            )
        return httpx.Response(404)

    settings = Settings(
        broker_mode="kiwoom",
        kiwoom_env="mock",
        live_trading_enabled=False,
        kiwoom_app_key="synthetic-key",
        kiwoom_secret_key="synthetic-secret",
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
        assert summary.cash == 100_000_000.0
        assert summary.total_equity == 100_000_000.0

        quote = await client.fetch_quote("005930")
        assert quote.price == 182_400.0
        assert quote.change == -4_600.0
        assert quote.change_pct == -2.46
        assert quote.volume == 11_748_076
        assert await client.get_reference_price("005930") == 182_400.0


@pytest.mark.asyncio
async def test_kiwoom_rest_retries_on_http_429() -> None:
    quote_attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal quote_attempts
        if request.url.path == "/oauth2/token":
            return httpx.Response(
                200, json={"token": "mock-tok", "expires_dt": "20991231235959"}
            )
        if request.url.path == "/api/dostk/stkinfo":
            quote_attempts += 1
            if quote_attempts == 1:
                return httpx.Response(429, json={"return_code": -1, "return_msg": "Rate limit"})
            return httpx.Response(
                200,
                json={
                    "return_code": 0,
                    "stk_cd": "005930",
                    "stk_nm": "삼성전자",
                    "cur_prc": "182400",
                    "pred_pre": "0",
                    "flu_rt": "0.00",
                    "trde_qty": "1000",
                },
            )
        return httpx.Response(404)

    settings = Settings(
        broker_mode="kiwoom",
        kiwoom_env="mock",
        live_trading_enabled=False,
        kiwoom_app_key="synthetic-key",
        kiwoom_secret_key="synthetic-secret",
    )
    async with httpx.AsyncClient(
        base_url=settings.kiwoom_base_url, transport=httpx.MockTransport(handler)
    ) as http_client:
        client = KiwoomRestClient(
            settings=settings,
            http_client=http_client,
            rate_limiter=AsyncTokenBucketLimiter(rate=50, per_seconds=1.0),
        )
        quote = await client.fetch_quote("005930")
        assert quote_attempts == 2
        assert quote.price == 182_400.0
