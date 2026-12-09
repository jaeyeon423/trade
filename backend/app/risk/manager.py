"""Pre-trade risk validation, idempotency guard, and emergency kill-switch."""

from __future__ import annotations

import re

from app.models.schemas import AccountSummary, OrderRequest, OrderSide, RiskStatus

KRX_SYMBOL_RE = re.compile(r"^\d{6}$")


class RiskViolationError(RuntimeError):
    """Raised when an order violates a pre-trade risk policy or kill-switch."""


class DuplicateOrderError(RiskViolationError):
    """Raised when a client_order_id has already been submitted."""


class RiskManager:
    """Enforces pre-trade capital limits and emergency kill-switch state."""

    def __init__(
        self,
        *,
        max_single_order_krw: float,
        max_daily_loss_pct: float,
        max_position_weight_pct: float,
    ) -> None:
        self._max_single_order_krw = float(max_single_order_krw)
        self._max_daily_loss_pct = float(max_daily_loss_pct)
        self._max_position_weight_pct = float(max_position_weight_pct)
        self._kill_switch_active = False
        self._kill_switch_reason = ""
        self._seen_client_order_ids: set[str] = set()

    def activate_kill_switch(self, reason: str = "Manual emergency stop") -> RiskStatus:
        self._kill_switch_active = True
        self._kill_switch_reason = reason.strip() or "Manual emergency stop"
        return self.status()

    def deactivate_kill_switch(self) -> RiskStatus:
        self._kill_switch_active = False
        self._kill_switch_reason = ""
        return self.status()

    def can_cancel_orders(self) -> bool:
        """Order cancellations remain allowed even while kill-switch is engaged."""
        return True

    def status(self) -> RiskStatus:
        return RiskStatus(
            kill_switch_active=self._kill_switch_active,
            kill_switch_reason=self._kill_switch_reason,
            max_single_order_krw=self._max_single_order_krw,
            max_daily_loss_pct=self._max_daily_loss_pct,
            max_position_weight_pct=self._max_position_weight_pct,
        )

    def record_client_order_id(self, client_order_id: str | None) -> None:
        if client_order_id:
            self._seen_client_order_ids.add(client_order_id)

    def validate_order(
        self,
        order: OrderRequest,
        *,
        reference_price: float,
        account: AccountSummary,
    ) -> None:
        """Validate order against kill-switch, symbol format, sizing, and loss limits."""
        if self._kill_switch_active:
            raise RiskViolationError(
                f"Kill-Switch active ({self._kill_switch_reason}); new orders are blocked."
            )

        if not KRX_SYMBOL_RE.fullmatch(order.symbol):
            raise RiskViolationError(f"Invalid 6-digit KRX stock code: {order.symbol}")

        if order.quantity <= 0:
            raise RiskViolationError("Order quantity must be positive.")

        if order.client_order_id and order.client_order_id in self._seen_client_order_ids:
            raise DuplicateOrderError(
                f"Duplicate client_order_id detected: {order.client_order_id}"
            )

        effective_price = float(order.price) if order.price is not None else float(reference_price)
        if effective_price <= 0:
            raise RiskViolationError("Reference price must be positive for order validation.")

        order_notional = effective_price * order.quantity
        if order_notional > self._max_single_order_krw:
            raise RiskViolationError(
                f"Order notional {order_notional:,.0f} KRW exceeds max single order limit "
                f"{self._max_single_order_krw:,.0f} KRW."
            )

        if order.side == OrderSide.BUY:
            if account.daily_start_equity > 0:
                loss_pct = (
                    (account.daily_start_equity - account.total_equity)
                    / account.daily_start_equity
                    * 100.0
                )
                if loss_pct >= self._max_daily_loss_pct:
                    raise RiskViolationError(
                        f"Daily loss {loss_pct:.2f}% reached max daily loss limit "
                        f"{self._max_daily_loss_pct:.2f}%."
                    )

            existing_pos = next(
                (p for p in account.positions if p.symbol == order.symbol), None
            )
            existing_val = existing_pos.market_value if existing_pos else 0.0
            projected_val = existing_val + order_notional
            equity = max(account.total_equity, 1.0)
            projected_weight = projected_val / equity * 100.0
            if projected_weight > self._max_position_weight_pct:
                raise RiskViolationError(
                    f"Projected position weight {projected_weight:.1f}% exceeds max weight "
                    f"{self._max_position_weight_pct:.1f}%."
                )
