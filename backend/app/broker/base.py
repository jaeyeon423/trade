"""Abstract broker contract and shared broker errors."""

from __future__ import annotations

from abc import ABC, abstractmethod

from app.models.schemas import (
    AccountSummary,
    Candle,
    OrderRecord,
    OrderRequest,
    QuoteTick,
    SymbolInfo,
)


class BrokerError(RuntimeError):
    """Base error for broker operations."""


class InsufficientFundsError(BrokerError):
    """Raised when account cash is insufficient to cover a buy order."""


class InsufficientSharesError(BrokerError):
    """Raised when held quantity is insufficient to cover a sell order."""


class OrderNotFoundError(BrokerError):
    """Raised when an order ID cannot be located for cancellation."""


class BrokerClient(ABC):
    """Unified interface implemented by PaperBroker and KiwoomRestClient."""

    @abstractmethod
    async def get_account_summary(self) -> AccountSummary:
        """Return account cash, equity, and positions."""

    @abstractmethod
    async def get_daily_candles(self, symbol: str, days: int = 90) -> list[Candle]:
        """Return chronological daily OHLCV candles for a symbol."""

    @abstractmethod
    async def place_order(self, order: OrderRequest) -> OrderRecord:
        """Submit a buy or sell order."""

    @abstractmethod
    async def cancel_order(
        self, order_id: str, symbol: str = "", quantity: int = 0
    ) -> OrderRecord:
        """Cancel an open order."""

    @abstractmethod
    async def list_orders(self) -> list[OrderRecord]:
        """List recent orders."""

    @abstractmethod
    def list_symbols(self) -> list[SymbolInfo]:
        """Return watchlist symbols with latest quotes."""

    @abstractmethod
    def get_quote(self, symbol: str) -> QuoteTick:
        """Return latest cached quote for a symbol."""
