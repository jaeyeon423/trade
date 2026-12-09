"""REST API endpoints for market data, orders, risk control, auto-bot, and backtesting."""

from __future__ import annotations

import logging
import math
import secrets
from typing import TYPE_CHECKING, Any

import pandas as pd
from fastapi import (
    APIRouter,
    Depends,
    Header,
    HTTPException,
    Path,
    Query,
    Request,
    Response,
    status,
)

from app.broker.base import BrokerError, OrderNotFoundError
from app.broker.kiwoom_rest import KiwoomRestClient
from app.broker.paper_broker import PaperBroker
from app.config import LiveTradingDisabledError
from app.experiment.manager import MockExperimentManager
from app.experiment.report_store import ReportBlobStore
from app.market_intel.models import GlobalIntelSnapshot
from app.models.schemas import (
    AccountSummary,
    BacktestRequest,
    BacktestResult,
    BotStartRequest,
    BotStatus,
    Candle,
    HealthResponse,
    KillSwitchRequest,
    OrderRecord,
    OrderRequest,
    OrderType,
    RiskStatus,
    StrategyCompareRequest,
    StrategyCompareResult,
    SymbolInfo,
    WalkForwardRequest,
    WalkForwardResult,
)
from app.risk.manager import DuplicateOrderError, RiskViolationError
from app.strategies.indicators import compute_rsi, compute_sma

if TYPE_CHECKING:
    from app.main import AppContainer

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1")


def get_container(request: Request) -> AppContainer:
    return request.app.state.container


def require_api_auth(
    authorization: str | None = Header(default=None),
    container: AppContainer = Depends(get_container),
) -> None:
    """Enforce Bearer token auth when API_AUTH_TOKEN is configured."""
    expected = container.settings.api_auth_token.get_secret_value()
    if not expected:
        return
    prefix = "Bearer "
    if not authorization or not authorization.startswith(prefix):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid Bearer token",
        )
    provided = authorization[len(prefix) :]
    if not secrets.compare_digest(provided, expected):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid Bearer token",
        )


def _clean_num(val: float | None) -> float | None:
    if val is None or math.isnan(val) or math.isinf(val):
        return None
    return round(float(val), 2)


async def _safe_broadcast(container: AppContainer) -> None:
    try:
        await container.broadcast_snapshot()
    except Exception:
        logger.exception("Failed to broadcast snapshot after state change")


@router.get("/health", response_model=HealthResponse)
async def health(container: AppContainer = Depends(get_container)) -> HealthResponse:
    return HealthResponse(
        status="ok",
        broker_mode=container.settings.broker_mode,
        kiwoom_env=container.settings.kiwoom_env,
        kill_switch_active=container.risk.status().kill_switch_active,
        bot_running=container.auto_trader.status().running,
    )


@router.get("/symbols", response_model=list[SymbolInfo], dependencies=[Depends(require_api_auth)])
async def list_symbols(container: AppContainer = Depends(get_container)) -> list[SymbolInfo]:
    if isinstance(container.broker, KiwoomRestClient):
        try:
            return await container.broker.refresh_watchlist_quotes()
        except (BrokerError, LiveTradingDisabledError):
            logger.warning("Failed to refresh Kiwoom watchlist quotes; returning cached list")
    elif isinstance(container.broker, PaperBroker) and container.broker.live_quotes_enabled:
        return await container.broker.refresh_watchlist_quotes()
    return container.broker.list_symbols()


@router.get("/account", response_model=AccountSummary, dependencies=[Depends(require_api_auth)])
async def get_account(container: AppContainer = Depends(get_container)) -> AccountSummary:
    try:
        if isinstance(container.broker, PaperBroker) and container.broker.live_quotes_enabled:
            await container.broker.refresh_watchlist_quotes()
        return await container.broker.get_account_summary()
    except (BrokerError, LiveTradingDisabledError) as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc


@router.get(
    "/chart/{symbol}",
    response_model=list[Candle],
    dependencies=[Depends(require_api_auth)],
)
async def get_chart(
    symbol: str = Path(..., pattern=r"^\d{6}$"),
    days: int = Query(default=90, ge=10, le=365),
    container: AppContainer = Depends(get_container),
) -> list[Candle]:
    warmup = max(days + 60, 150)
    try:
        raw_candles = await container.broker.get_daily_candles(symbol, days=warmup)
    except (BrokerError, LiveTradingDisabledError) as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    if not raw_candles:
        return []

    closes = pd.Series([c.close for c in raw_candles], dtype=float)
    sma20 = compute_sma(closes, 20)
    sma60 = compute_sma(closes, 60)
    rsi14 = compute_rsi(closes, 14)

    enriched: list[Candle] = []
    for idx, candle in enumerate(raw_candles):
        enriched.append(
            candle.model_copy(
                update={
                    "sma20": _clean_num(sma20.iloc[idx]),
                    "sma60": _clean_num(sma60.iloc[idx]),
                    "rsi14": _clean_num(rsi14.iloc[idx]),
                }
            )
        )
    return enriched[-days:]


@router.get("/orders", response_model=list[OrderRecord], dependencies=[Depends(require_api_auth)])
async def list_orders(container: AppContainer = Depends(get_container)) -> list[OrderRecord]:
    try:
        return await container.broker.list_orders()
    except BrokerError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc


@router.post(
    "/orders",
    response_model=OrderRecord,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_api_auth)],
)
async def create_order(
    order: OrderRequest,
    container: AppContainer = Depends(get_container),
) -> OrderRecord:
    try:
        async with container.order_lock:
            if isinstance(container.broker, PaperBroker) and container.broker.live_quotes_enabled:
                await container.broker.refresh_watchlist_quotes()
            account = await container.broker.get_account_summary()
            open_orders = await container.broker.list_orders()
            if order.order_type == OrderType.LIMIT and order.price is not None:
                ref_price = order.price
            elif isinstance(container.broker, KiwoomRestClient):
                ref_price = await container.broker.get_reference_price(order.symbol)
            else:
                ref_price = container.broker.get_quote(order.symbol).price

            container.risk.validate_order(
                order,
                reference_price=ref_price,
                account=account,
                open_orders=open_orders,
            )
            container.risk.record_client_order_id(order.client_order_id)
            try:
                record = await container.broker.place_order(order)
            except Exception:
                container.risk.release_client_order_id(order.client_order_id)
                raise
    except DuplicateOrderError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except RiskViolationError as exc:
        code = (
            status.HTTP_403_FORBIDDEN
            if container.risk.status().kill_switch_active
            else status.HTTP_400_BAD_REQUEST
        )
        raise HTTPException(status_code=code, detail=str(exc)) from exc
    except (BrokerError, LiveTradingDisabledError, ValueError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    await _safe_broadcast(container)
    return record


@router.post(
    "/orders/{order_id}/cancel",
    response_model=OrderRecord,
    dependencies=[Depends(require_api_auth)],
)
async def cancel_order(
    order_id: str = Path(..., min_length=1, max_length=64),
    symbol: str = Query(default="", pattern=r"^(\d{6})?$"),
    quantity: int = Query(default=0, ge=0, le=1_000_000),
    container: AppContainer = Depends(get_container),
) -> OrderRecord:
    try:
        async with container.order_lock:
            record = await container.broker.cancel_order(
                order_id, symbol=symbol, quantity=quantity
            )
    except OrderNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except (BrokerError, LiveTradingDisabledError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    await _safe_broadcast(container)
    return record


@router.get("/risk/status", response_model=RiskStatus, dependencies=[Depends(require_api_auth)])
async def risk_status(container: AppContainer = Depends(get_container)) -> RiskStatus:
    return container.risk.status()


@router.post(
    "/risk/kill-switch",
    response_model=RiskStatus,
    dependencies=[Depends(require_api_auth)],
)
async def toggle_kill_switch(
    payload: KillSwitchRequest,
    container: AppContainer = Depends(get_container),
) -> RiskStatus:
    async with container.order_lock:
        if payload.active:
            status_obj = container.risk.activate_kill_switch(payload.reason)
            await container.auto_trader.stop()
        else:
            status_obj = container.risk.deactivate_kill_switch()
    await _safe_broadcast(container)
    return status_obj


@router.get("/bot/status", response_model=BotStatus, dependencies=[Depends(require_api_auth)])
async def bot_status(container: AppContainer = Depends(get_container)) -> BotStatus:
    return container.auto_trader.status()


@router.post("/bot/start", response_model=BotStatus, dependencies=[Depends(require_api_auth)])
async def bot_start(
    payload: BotStartRequest,
    container: AppContainer = Depends(get_container),
) -> BotStatus:
    try:
        bot = await container.auto_trader.start(payload)
    except (RiskViolationError, ValueError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    await _safe_broadcast(container)
    return bot


@router.post("/bot/stop", response_model=BotStatus, dependencies=[Depends(require_api_auth)])
async def bot_stop(container: AppContainer = Depends(get_container)) -> BotStatus:
    bot = await container.auto_trader.stop()
    await _safe_broadcast(container)
    return bot


@router.post(
    "/bot/evaluate-once",
    response_model=BotStatus,
    dependencies=[Depends(require_api_auth)],
)
async def bot_evaluate_once(container: AppContainer = Depends(get_container)) -> BotStatus:
    bot = await container.auto_trader.evaluate_once()
    await _safe_broadcast(container)
    return bot


@router.post("/backtest", response_model=BacktestResult, dependencies=[Depends(require_api_auth)])
async def run_backtest(
    payload: BacktestRequest,
    container: AppContainer = Depends(get_container),
) -> BacktestResult:
    df = await _load_backtest_df(container, payload.symbol, payload.days)
    try:
        return container.backtester.run(df, payload)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post(
    "/backtest/walk-forward",
    response_model=WalkForwardResult,
    dependencies=[Depends(require_api_auth)],
)
async def run_walk_forward(
    payload: WalkForwardRequest,
    container: AppContainer = Depends(get_container),
) -> WalkForwardResult:
    df = await _load_backtest_df(container, payload.symbol, payload.days)
    try:
        return container.backtester.run_walk_forward(df, payload)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post(
    "/backtest/compare",
    response_model=StrategyCompareResult,
    dependencies=[Depends(require_api_auth)],
)
async def compare_strategies(
    payload: StrategyCompareRequest,
    container: AppContainer = Depends(get_container),
) -> StrategyCompareResult:
    df = await _load_backtest_df(container, payload.symbol, payload.days)
    try:
        return container.backtester.compare_strategies(df, payload)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.get(
    "/experiment/status",
    dependencies=[Depends(require_api_auth)],
)
async def experiment_status(
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    return MockExperimentManager(settings=container.settings).get_status()


@router.get(
    "/experiment/report",
    dependencies=[Depends(require_api_auth)],
)
async def experiment_report(
    response: Response,
    report_date: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    store = ReportBlobStore(container.settings)
    snap = await store.load_snapshot(report_date=report_date)
    if snap is None:
        return {
            "available": False,
            "source": "empty",
            "message": "아직 로컬에서 업로드된 일일 보고서가 없습니다.",
        }
    return snap.model_dump()


@router.get(
    "/market-intel",
    response_model=GlobalIntelSnapshot,
    dependencies=[Depends(require_api_auth)],
)
async def market_intel(
    force_refresh: bool = Query(default=False),
    container: AppContainer = Depends(get_container),
) -> GlobalIntelSnapshot:
    return await container.intel_service.get_snapshot(force_refresh=force_refresh)


async def _load_backtest_df(container: AppContainer, symbol: str, days: int) -> pd.DataFrame:
    try:
        candles = await container.broker.get_daily_candles(symbol, days=days)
    except (BrokerError, LiveTradingDisabledError) as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc
    if not candles:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No candle data available for {symbol}",
        )
    return pd.DataFrame([c.model_dump() for c in candles])
