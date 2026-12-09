"""REST API endpoints for market data, orders, risk control, auto-bot, and backtesting."""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

import pandas as pd
from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, status

from app.broker.base import BrokerError, OrderNotFoundError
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
    RiskStatus,
    SymbolInfo,
)
from app.risk.manager import DuplicateOrderError, RiskViolationError
from app.strategies.indicators import compute_rsi, compute_sma

if TYPE_CHECKING:
    from app.main import AppContainer

router = APIRouter(prefix="/api/v1")


def get_container(request: Request) -> AppContainer:
    return request.app.state.container


def _clean_num(val: float) -> float | None:
    if val is None or math.isnan(val) or math.isinf(val):
        return None
    return round(float(val), 2)


@router.get("/health", response_model=HealthResponse)
async def health(container: AppContainer = Depends(get_container)) -> HealthResponse:
    return HealthResponse(
        status="ok",
        broker_mode=container.settings.broker_mode,
        kiwoom_env=container.settings.kiwoom_env,
        kill_switch_active=container.risk.status().kill_switch_active,
        bot_running=container.auto_trader.status().running,
    )


@router.get("/symbols", response_model=list[SymbolInfo])
async def list_symbols(container: AppContainer = Depends(get_container)) -> list[SymbolInfo]:
    return container.broker.list_symbols()


@router.get("/account", response_model=AccountSummary)
async def get_account(container: AppContainer = Depends(get_container)) -> AccountSummary:
    try:
        return await container.broker.get_account_summary()
    except BrokerError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc


@router.get("/chart/{symbol}", response_model=list[Candle])
async def get_chart(
    symbol: str = Path(..., pattern=r"^\d{6}$"),
    days: int = Query(default=90, ge=10, le=365),
    container: AppContainer = Depends(get_container),
) -> list[Candle]:
    # Fetch extra warmup bars for SMA60/RSI14 then slice to requested days
    warmup = max(days + 60, 150)
    raw_candles = await container.broker.get_daily_candles(symbol, days=warmup)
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


@router.get("/orders", response_model=list[OrderRecord])
async def list_orders(container: AppContainer = Depends(get_container)) -> list[OrderRecord]:
    return await container.broker.list_orders()


@router.post("/orders", response_model=OrderRecord, status_code=status.HTTP_201_CREATED)
async def create_order(
    order: OrderRequest,
    container: AppContainer = Depends(get_container),
) -> OrderRecord:
    try:
        account = await container.broker.get_account_summary()
        quote = container.broker.get_quote(order.symbol)
        ref_price = order.price if order.price is not None else quote.price
        container.risk.validate_order(order, reference_price=ref_price, account=account)
        record = await container.broker.place_order(order)
        container.risk.record_client_order_id(order.client_order_id)
        await container.broadcast_snapshot()
        return record
    except DuplicateOrderError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except RiskViolationError as exc:
        code = (
            status.HTTP_403_FORBIDDEN
            if container.risk.status().kill_switch_active
            else status.HTTP_400_BAD_REQUEST
        )
        raise HTTPException(status_code=code, detail=str(exc)) from exc
    except BrokerError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post("/orders/{order_id}/cancel", response_model=OrderRecord)
async def cancel_order(
    order_id: str,
    symbol: str = Query(default=""),
    quantity: int = Query(default=0, ge=0),
    container: AppContainer = Depends(get_container),
) -> OrderRecord:
    try:
        record = await container.broker.cancel_order(order_id, symbol=symbol, quantity=quantity)
        await container.broadcast_snapshot()
        return record
    except OrderNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except BrokerError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.get("/risk/status", response_model=RiskStatus)
async def risk_status(container: AppContainer = Depends(get_container)) -> RiskStatus:
    return container.risk.status()


@router.post("/risk/kill-switch", response_model=RiskStatus)
async def toggle_kill_switch(
    payload: KillSwitchRequest,
    container: AppContainer = Depends(get_container),
) -> RiskStatus:
    if payload.active:
        status_obj = container.risk.activate_kill_switch(payload.reason)
        await container.auto_trader.stop()
    else:
        status_obj = container.risk.deactivate_kill_switch()
    await container.broadcast_snapshot()
    return status_obj


@router.get("/bot/status", response_model=BotStatus)
async def bot_status(container: AppContainer = Depends(get_container)) -> BotStatus:
    return container.auto_trader.status()


@router.post("/bot/start", response_model=BotStatus)
async def bot_start(
    payload: BotStartRequest,
    container: AppContainer = Depends(get_container),
) -> BotStatus:
    try:
        bot = await container.auto_trader.start(payload)
        await container.broadcast_snapshot()
        return bot
    except RiskViolationError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@router.post("/bot/stop", response_model=BotStatus)
async def bot_stop(container: AppContainer = Depends(get_container)) -> BotStatus:
    bot = await container.auto_trader.stop()
    await container.broadcast_snapshot()
    return bot


@router.post("/bot/evaluate-once", response_model=BotStatus)
async def bot_evaluate_once(container: AppContainer = Depends(get_container)) -> BotStatus:
    bot = await container.auto_trader.evaluate_once()
    await container.broadcast_snapshot()
    return bot


@router.post("/backtest", response_model=BacktestResult)
async def run_backtest(
    payload: BacktestRequest,
    container: AppContainer = Depends(get_container),
) -> BacktestResult:
    candles = await container.broker.get_daily_candles(payload.symbol, days=payload.days)
    if not candles:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No candle data available for {payload.symbol}",
        )
    df = pd.DataFrame([c.model_dump() for c in candles])
    try:
        return container.backtester.run(df, payload)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
