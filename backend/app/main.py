"""FastAPI application entrypoint, container wiring, and live WebSocket hub."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from urllib.parse import urlparse

from fastapi import FastAPI, WebSocket, WebSocketDisconnect, status
from fastapi.middleware.cors import CORSMiddleware

from app.api.routes import router as api_router
from app.backtest.engine import BacktestEngine
from app.broker.base import BrokerClient, BrokerError
from app.broker.kiwoom_rest import KiwoomRestClient
from app.broker.paper_broker import PaperBroker
from app.config import Settings
from app.engine.auto_trader import AutoTrader
from app.market_intel.service import GlobalMarketIntelService
from app.risk.manager import RiskManager

logger = logging.getLogger(__name__)
MAX_WS_CLIENTS = 32


class AppContainer:
    """Holds shared stateful trading services for a FastAPI app instance."""

    def __init__(
        self,
        settings: Settings,
        *,
        enable_live_intel: bool = True,
        enable_live_quotes: bool = False,
    ) -> None:
        self.settings = settings
        self.order_lock = asyncio.Lock()
        self.broker: BrokerClient = self._create_broker(
            settings, enable_live_quotes=enable_live_quotes
        )
        self.risk = RiskManager(
            max_single_order_krw=settings.max_single_order_krw,
            max_daily_loss_pct=settings.max_daily_loss_pct,
            max_position_weight_pct=settings.max_position_weight_pct,
        )
        self.intel_service = GlobalMarketIntelService(enabled=enable_live_intel)
        self.auto_trader = AutoTrader(
            self.broker,
            self.risk,
            order_lock=self.order_lock,
            intel_service=self.intel_service,
        )
        self.backtester = BacktestEngine()
        self.ws_clients: set[WebSocket] = set()

    @staticmethod
    def _create_broker(
        settings: Settings, *, enable_live_quotes: bool = False
    ) -> BrokerClient:
        if settings.broker_mode == "kiwoom":
            return KiwoomRestClient(settings=settings)
        return PaperBroker(
            initial_cash=settings.initial_paper_cash,
            account_no="PAPER-KRX-01",
            enable_live_quotes=enable_live_quotes,
        )

    async def build_snapshot(self, event_type: str = "snapshot") -> dict[str, Any]:
        if isinstance(self.broker, KiwoomRestClient):
            try:
                quotes = await self.broker.refresh_watchlist_quotes()
            except BrokerError:
                quotes = self.broker.list_symbols()
        elif isinstance(self.broker, PaperBroker) and self.broker.live_quotes_enabled:
            quotes = await self.broker.refresh_watchlist_quotes()
        else:
            quotes = self.broker.list_symbols()
        account = await self.broker.get_account_summary()
        return {
            "type": event_type,
            "quotes": [s.model_dump() for s in quotes],
            "account": account.model_dump(),
            "bot": self.auto_trader.status().model_dump(),
            "risk": self.risk.status().model_dump(),
        }

    async def broadcast_snapshot(self, event_type: str = "snapshot") -> None:
        clients = list(self.ws_clients)
        if not clients:
            return
        payload = await self.build_snapshot(event_type=event_type)

        async def _send(ws: WebSocket) -> WebSocket | None:
            try:
                await asyncio.wait_for(ws.send_json(payload), timeout=2.0)
                return None
            except Exception:
                return ws

        results = await asyncio.gather(*(_send(ws) for ws in clients), return_exceptions=False)
        for stale in results:
            if stale is not None:
                self.ws_clients.discard(stale)


def _is_ws_origin_allowed(websocket: WebSocket, settings: Settings) -> bool:
    origin = websocket.headers.get("origin")
    if origin is None:
        # Non-browser clients / TestClient do not send an Origin header
        return True
    origin_host = (urlparse(origin).netloc or "").lower()
    forwarded_host = (
        (websocket.headers.get("x-forwarded-host") or "").split(",")[0].strip().lower()
    )
    req_host = (websocket.headers.get("host") or "").strip().lower()
    if origin_host and origin_host in {h for h in (forwarded_host, req_host) if h}:
        return True
    return origin in settings.cors_origin_list


def _is_ws_auth_allowed(websocket: WebSocket, settings: Settings) -> bool:
    expected = settings.api_auth_token.get_secret_value()
    if not expected:
        return True
    auth = websocket.headers.get("authorization", "")
    token = auth[7:] if auth.startswith("Bearer ") else websocket.query_params.get("token", "")
    return bool(token) and secrets.compare_digest(token, expected)


def create_app(
    settings: Settings | None = None,
    *,
    enable_background_ticks: bool = True,
    enable_live_intel: bool | None = None,
    enable_live_quotes: bool | None = None,
) -> FastAPI:
    resolved_settings = settings or Settings()
    resolved_live_intel = (
        enable_background_ticks if enable_live_intel is None else enable_live_intel
    )
    resolved_live_quotes = (
        enable_background_ticks if enable_live_quotes is None else enable_live_quotes
    )
    container = AppContainer(
        resolved_settings,
        enable_live_intel=resolved_live_intel,
        enable_live_quotes=resolved_live_quotes,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        tick_task: asyncio.Task[None] | None = None

        async def _live_tick_loop() -> None:
            while True:
                if isinstance(container.broker, PaperBroker):
                    interval = 60.0 if container.broker.live_quotes_enabled else 2.0
                else:
                    interval = 15.0
                await asyncio.sleep(interval)
                try:
                    if isinstance(container.broker, PaperBroker):
                        if container.broker.live_quotes_enabled:
                            if container.ws_clients:
                                await container.broadcast_snapshot(event_type="tick")
                        else:
                            container.broker.step_ticks()
                            await container.broadcast_snapshot(event_type="tick")
                    elif isinstance(container.broker, KiwoomRestClient) and container.ws_clients:
                        await container.broadcast_snapshot(event_type="tick")
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception("Background live tick loop error")

        if enable_background_ticks and isinstance(
            container.broker, (PaperBroker, KiwoomRestClient)
        ):
            tick_task = asyncio.create_task(_live_tick_loop())

        try:
            yield
        finally:
            await container.auto_trader.stop()
            if tick_task is not None:
                tick_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await tick_task
            for ws in list(container.ws_clients):
                with contextlib.suppress(Exception):
                    await ws.close()
            container.ws_clients.clear()
            if isinstance(container.broker, KiwoomRestClient):
                await container.broker.aclose()

    disable_docs = resolved_settings.kiwoom_env == "live" and resolved_settings.live_trading_enabled
    app = FastAPI(
        title="Kiwoom Stock Auto-Trading API",
        version="0.1.0",
        lifespan=lifespan,
        docs_url=None if disable_docs else "/docs",
        redoc_url=None if disable_docs else "/redoc",
        openapi_url=None if disable_docs else "/openapi.json",
    )
    app.state.container = container

    app.add_middleware(
        CORSMiddleware,
        allow_origins=resolved_settings.cors_origin_list,
        allow_credentials=False,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type"],
    )
    app.include_router(api_router)

    @app.websocket("/ws/live")
    async def websocket_live(websocket: WebSocket) -> None:
        if not _is_ws_origin_allowed(websocket, resolved_settings):
            await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
            return
        if not _is_ws_auth_allowed(websocket, resolved_settings):
            await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
            return
        if len(container.ws_clients) >= MAX_WS_CLIENTS:
            await websocket.close(code=status.WS_1013_TRY_AGAIN_LATER)
            return

        await websocket.accept()
        try:
            snapshot = await container.build_snapshot(event_type="snapshot")
            await websocket.send_json(snapshot)
            container.ws_clients.add(websocket)
            while True:
                msg = await websocket.receive_text()
                if len(msg) > 4096:
                    await websocket.close(code=status.WS_1009_MESSAGE_TOO_BIG)
                    break
        except WebSocketDisconnect:
            pass
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("WebSocket client error")
        finally:
            container.ws_clients.discard(websocket)

    return app


app = create_app()
