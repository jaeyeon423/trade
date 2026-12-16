import pytest

from app.models.schemas import AccountSummary, OrderRequest, OrderSide, OrderType, Position
from app.risk.manager import DuplicateOrderError, RiskManager, RiskViolationError


def _make_account(
    *,
    cash: float = 10_000_000.0,
    total_equity: float = 10_000_000.0,
    daily_start_equity: float = 10_000_000.0,
    positions: list[Position] | None = None,
) -> AccountSummary:
    daily_pnl = total_equity - daily_start_equity
    daily_pnl_pct = (daily_pnl / daily_start_equity * 100.0) if daily_start_equity else 0.0
    return AccountSummary(
        account_no="PAPER-KRX-01",
        cash=cash,
        total_equity=total_equity,
        daily_start_equity=daily_start_equity,
        daily_pnl=daily_pnl,
        daily_pnl_pct=daily_pnl_pct,
        unrealized_pnl=0.0,
        positions=positions or [],
    )


def test_risk_manager_blocks_when_kill_switch_active() -> None:
    risk = RiskManager(
        max_single_order_krw=5_000_000.0,
        max_daily_loss_pct=3.0,
        max_position_weight_pct=40.0,
    )
    risk.activate_kill_switch("Emergency halt")
    assert risk.status().kill_switch_active is True
    assert risk.can_cancel_orders() is True

    order = OrderRequest(
        symbol="005930", side=OrderSide.BUY, order_type=OrderType.MARKET, quantity=5
    )
    with pytest.raises(RiskViolationError, match="Kill-Switch"):
        risk.validate_order(order, reference_price=70_000.0, account=_make_account())


def test_risk_manager_enforces_max_single_order_and_weight_and_daily_loss() -> None:
    risk = RiskManager(
        max_single_order_krw=1_000_000.0,
        max_daily_loss_pct=3.0,
        max_position_weight_pct=25.0,
    )
    account = _make_account(cash=10_000_000.0, total_equity=10_000_000.0)

    # Exceeds 1,000,000 KRW max single order (20 * 70,000 = 1,400,000)
    too_big = OrderRequest(
        symbol="005930", side=OrderSide.BUY, order_type=OrderType.MARKET, quantity=20
    )
    with pytest.raises(RiskViolationError, match="max single order"):
        risk.validate_order(too_big, reference_price=70_000.0, account=account)

    # Exceeds 25% position weight when combining existing + new (existing 2,000,000 + 800,000 = 28%)
    account_with_pos = _make_account(
        cash=8_000_000.0,
        total_equity=10_000_000.0,
        positions=[
            Position(
                symbol="005930",
                name="삼성전자",
                quantity=25,
                avg_price=80_000.0,
                current_price=80_000.0,
                market_value=2_000_000.0,
                unrealized_pnl=0.0,
                return_pct=0.0,
            )
        ],
    )
    over_weight = OrderRequest(
        symbol="005930", side=OrderSide.BUY, order_type=OrderType.LIMIT, quantity=10, price=80_000.0
    )
    with pytest.raises(RiskViolationError, match="weight"):
        risk.validate_order(over_weight, reference_price=80_000.0, account=account_with_pos)

    # Exceeds 3% daily loss (equity 10M -> 9.6M = -4%), blocks new buys but allows sells
    losing_account = _make_account(
        cash=1_600_000.0,
        total_equity=9_600_000.0,
        daily_start_equity=10_000_000.0,
        positions=[
            Position(
                symbol="005930",
                name="삼성전자",
                quantity=100,
                avg_price=84_000.0,
                current_price=80_000.0,
                market_value=8_000_000.0,
                unrealized_pnl=-400_000.0,
                return_pct=-4.76,
            )
        ],
    )
    small_buy = OrderRequest(
        symbol="000660", side=OrderSide.BUY, order_type=OrderType.LIMIT, quantity=1, price=150_000.0
    )
    with pytest.raises(RiskViolationError, match="daily loss"):
        risk.validate_order(small_buy, reference_price=150_000.0, account=losing_account)

    allowed_sell = OrderRequest(
        symbol="005930", side=OrderSide.SELL, order_type=OrderType.MARKET, quantity=5
    )
    risk.validate_order(allowed_sell, reference_price=80_000.0, account=losing_account)


def test_risk_manager_blocks_duplicate_client_order_id() -> None:
    risk = RiskManager(
        max_single_order_krw=5_000_000.0,
        max_daily_loss_pct=5.0,
        max_position_weight_pct=50.0,
    )
    account = _make_account()
    order = OrderRequest(
        symbol="005930",
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=5,
        client_order_id="cli-order-001",
    )
    risk.validate_order(order, reference_price=70_000.0, account=account)
    risk.record_client_order_id("cli-order-001")

    with pytest.raises(DuplicateOrderError):
        risk.validate_order(order, reference_price=70_000.0, account=account)


def test_risk_manager_allows_protective_sell_exceeding_max_single_order() -> None:
    risk = RiskManager(
        max_single_order_krw=1_000_000.0,
        max_daily_loss_pct=3.0,
        max_position_weight_pct=50.0,
    )
    account = _make_account(
        cash=5_000_000.0,
        total_equity=10_000_000.0,
        positions=[
            Position(
                symbol="005930",
                name="삼성전자",
                quantity=50,
                avg_price=90_000.0,
                current_price=100_000.0,
                market_value=5_000_000.0,
                unrealized_pnl=500_000.0,
                return_pct=11.11,
            )
        ],
    )
    # Protective SELL of full 5M position must NOT be blocked by 1M buy cap
    full_sell = OrderRequest(
        symbol="005930", side=OrderSide.SELL, order_type=OrderType.MARKET, quantity=50
    )
    risk.validate_order(full_sell, reference_price=100_000.0, account=account)

    # BUY above 1M is still blocked
    big_buy = OrderRequest(
        symbol="000660", side=OrderSide.BUY, order_type=OrderType.MARKET, quantity=20
    )
    with pytest.raises(RiskViolationError, match="max single order"):
        risk.validate_order(big_buy, reference_price=100_000.0, account=account)


def test_settings_requires_api_auth_token_when_live_enabled() -> None:
    from app.config import Settings

    with pytest.raises(ValueError, match="API_AUTH_TOKEN"):
        Settings(
            broker_mode="kiwoom",
            kiwoom_env="live",
            live_trading_enabled=True,
            kiwoom_app_key="k",
            kiwoom_secret_key="s",
            api_auth_token="",
        )

    # Mock mode continues to allow empty token in local dev
    mock_s = Settings(
        broker_mode="paper",
        kiwoom_env="mock",
        live_trading_enabled=False,
        api_auth_token="",
    )
    assert mock_s.kiwoom_env == "mock"
