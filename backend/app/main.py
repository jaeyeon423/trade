"""FastAPI application entrypoint, container wiring, and live WebSocket hub."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware

from app.api.routes import router as api_router
from app.backtest.engine import BacktestEngine
from app.broker.base import BrokerClient
from app.broker.kiwoom_rest import KiwoomRestClient
from app.broker.paper_broker import PaperBroker
from app.config import Settings
from app.engine.auto_trader import AutoTrader
from app.risk.manager import RiskManager


class AppContainer:
    """Holds shared stateful trading services for a FastAPI app instance."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.broker: BrokerClient = self._create_broker(settings)
        self.risk = RiskManager(
            max_single_order_krw=settings.max_single_order_krw,
            max_daily_loss_pct=settings.max_daily_loss_pct,
            max_position_weight_pct=settings.max_position_weight_pct,
        )
        self.auto_trader = AutoTrader(self.broker, self.risk)
        self.backtester = BacktestEngine()
        self.ws_clients: set[WebSocket] = set()

    @staticmethod
    def _create_broker(settings: Settings) -> BrokerClient:
        if settings.broker_mode == "kiwoom":
            return KiwoomRestClient(settings=settings)
        return PaperBroker(
            initial_cash=settings.initial_paper_cash,
            account_no=settings.kiwoom_account_no,
        )

    async def build_snapshot(self, event_type: str = "snapshot") -> dict[str, Any]:
        account = await self.broker.get_account_summary()
        return {
            "type": event_type,
            "quotes": [s.model_dump() for s in self.broker.list_symbols()],
            "account": account.model_dump(),
            "bot": self.auto_trader.status().model_dump(),
            "risk": self.risk.status().model_dump(),
        }

    async def broadcast_snapshot(self, event_type: str = "snapshot") -> None:
        if not self.ws_clients:
            return
        payload = await self.build_snapshot(event_type=event_type)
        stale: list[WebSocket] = []
        for ws in list(self.ws_clients):
            try:
                await ws.send_json(payload)
            except Exception:
                stale.append(ws)
        for ws in stale:
            self.ws_clients.discard(ws)


def create_app(
    settings: Settings | None = None,
    *,
    enable_background_ticks: bool = True,
) -> FastAPI:
    resolved_settings = settings or Settings()
    container = AppContainer(resolved_settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        tick_task: asyncio.Task[None] | None = None

        async def _paper_tick_loop() -> None:
            while True:
                await asyncio.sleep(2.0)
                if isinstance(container.broker, PaperBroker):
                    container.broker.step_ticks()
                    await container.broadcast_snapshot(event_type="tick")

        if enable_background_ticks and isinstance(container.broker, PaperBroker):
            tick_task = asyncio.create_task(_paper_tick_loop())

        try:
            yield
        finally:
            await container.auto_trader.stop()
            if tick_task is not None:
                tick_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await tick_task
            if isinstance(container.broker, KiwoomRestClient):
                await container.broker.aclose()

    app = FastAPI(
        title="Kiwoom Stock Auto-Trading API",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.state.container = container

    app.add_middleware(
        CORSMiddleware,
        allow_origins=resolved_settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.include_router(api_router)

    @app.websocket("/ws/live")
    async def websocket_live(websocket: WebSocket) -> None:
        await websocket.accept()
        container.ws_clients.add(websocket)
        try:
            snapshot = await container.build_snapshot(event_type="snapshot")
            await websocket.send_json(snapshot)
            while True:
                # Keep connection open and ignore client heartbeat pings
                await websocket.receive_text()
        except WebSocketDisconnect:
            container.ws_clients.discard(websocket)
        except Exception:
            container.ws_clients.discard(websocket)

    return app


app = create_app()
