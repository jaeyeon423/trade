"""Persistent 30-day Kiwoom mock-investment orchestrator, reviewer, and tuner."""

from __future__ import annotations

import logging
import math
import os
import statistics
import tempfile
from collections import Counter, defaultdict
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4
from zoneinfo import ZoneInfo

import pandas as pd

from app.backtest.engine import STRATEGY_LABELS, BacktestEngine, create_strategy
from app.broker.base import BrokerClient, BrokerError
from app.broker.hybrid_mock import HybridMockBroker
from app.broker.kiwoom_rest import KiwoomRestClient
from app.broker.paper_broker import PaperBroker
from app.config import LiveTradingDisabledError, Settings
from app.experiment.models import (
    KOSPI8_NAME_MAP,
    DailyPostMortem,
    DailySnapshot,
    ExperimentConfig,
    ExperimentState,
    PreMarketStockPlan,
    PreMarketStrategyPlan,
    PublishedReportSnapshot,
    ReportAccountOverview,
    ReportStrategySummary,
    SymbolEvaluationSummary,
    TradeActionLog,
    TuningRecord,
)
from app.experiment.post_mortem import evaluate_daily_post_mortem
from app.experiment.report_store import ReportBlobStore
from app.market_intel.models import GlobalIntelSnapshot, InvestorFlow
from app.market_intel.service import GlobalMarketIntelService, evaluate_symbol_intel
from app.models.schemas import (
    AccountSummary,
    BacktestRequest,
    OrderRequest,
    OrderSide,
    OrderType,
    StrategyCompareRequest,
    StrategyName,
    WalkForwardRequest,
    WalkForwardResult,
)
from app.risk.manager import RiskManager, RiskViolationError
from app.strategies.indicators import compute_atr, compute_sma
from app.strategies.news_catalyst import NewsCatalystStrategy

KST = ZoneInfo("Asia/Seoul")
logger = logging.getLogger(__name__)
DEFAULT_EXPERIMENT_DIR = (
    Path(__file__).resolve().parents[3] / "experiments" / "mock-30d"
)
_LIVE_DATA_BROKERS = (KiwoomRestClient, HybridMockBroker)


def assert_mock_only(settings: Settings) -> None:
    """Enforce hard safety lock so autonomous experiments never touch live capital."""
    if settings.kiwoom_env != "mock" or settings.live_trading_enabled:
        raise LiveTradingDisabledError(
            "30-day autonomous experiment requires KIWOOM_ENV=mock and "
            "LIVE_TRADING_ENABLED=false."
        )


def is_krx_regular_hours(now_kst: datetime) -> bool:
    """Return True during KRX weekday trading window (09:00..15:25 KST)."""
    return now_kst.weekday() < 5 and (9, 0) <= (now_kst.hour, now_kst.minute) <= (15, 25)


def _is_eod_flatten_window(now_kst: datetime, hhmm: str) -> bool:
    """Return True when KST clock reaches or passes the configured EOD flatten time."""
    hh_str, mm_str = hhmm.split(":", 1)
    return (now_kst.hour, now_kst.minute) >= (int(hh_str), int(mm_str))


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
        os.replace(tmp_name, path)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def _to_backtest_request(
    config: ExperimentConfig, *, symbol: str, days: int = 240
) -> BacktestRequest:
    return BacktestRequest(
        symbol=symbol,
        strategy=config.strategy,
        days=days,
        initial_capital=10_000_000.0,
        short_window=config.short_window,
        long_window=config.long_window,
        rsi_period=config.rsi_period,
        rsi_oversold=config.rsi_oversold,
        rsi_overbought=config.rsi_overbought,
        breakout_k=config.breakout_k,
        use_noise_filter=config.use_noise_filter,
        momentum_window=config.momentum_window,
        trend_ma_window=config.trend_ma_window,
        use_regime_filter=config.use_regime_filter,
        stop_loss_atr_mult=config.stop_loss_atr_mult,
        trailing_stop_atr_mult=config.trailing_stop_atr_mult,
        target_volatility_pct=config.target_volatility_pct,
    )


class MockExperimentManager:
    """Coordinates morning trade sessions, evening EOD reviews, and guarded tuning."""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        base_dir: Path | None = None,
        broker: BrokerClient | None = None,
        intel_service: GlobalMarketIntelService | None = None,
        report_store: ReportBlobStore | None = None,
    ) -> None:
        self.settings = settings or Settings()
        self.base_dir = base_dir or DEFAULT_EXPERIMENT_DIR
        self._injected_broker = broker
        self.intel_service = intel_service or GlobalMarketIntelService()
        self.report_store = report_store or ReportBlobStore(
            self.settings, local_dir=self.base_dir
        )

    @property
    def config_path(self) -> Path:
        return self.base_dir / "config.json"

    @property
    def state_path(self) -> Path:
        return self.base_dir / "state.json"

    @property
    def reports_dir(self) -> Path:
        return self.base_dir / "reports"

    @property
    def changelog_path(self) -> Path:
        return self.base_dir / "CHANGELOG.md"

    @property
    def ledger_path(self) -> Path:
        return self.base_dir / "paper_ledger.json"

    def _create_broker(
        self, config: ExperimentConfig | None = None
    ) -> tuple[BrokerClient, bool]:
        if self._injected_broker is not None:
            return self._injected_broker, False
        if config is not None and config.execution_mode == "hybrid_local":
            if self.settings.broker_mode == "kiwoom":
                return (
                    HybridMockBroker(
                        KiwoomRestClient(settings=self.settings),
                        self.ledger_path,
                        initial_cash=config.local_initial_cash,
                    ),
                    True,
                )
            return (
                HybridMockBroker(
                    PaperBroker(initial_cash=config.local_initial_cash),
                    self.ledger_path,
                    initial_cash=config.local_initial_cash,
                ),
                False,
            )
        if self.settings.broker_mode == "kiwoom":
            return KiwoomRestClient(settings=self.settings), True
        return PaperBroker(initial_cash=self.settings.initial_paper_cash), False

    def load_or_init_config(self, now_kst: datetime | None = None) -> ExperimentConfig:
        if self.config_path.exists():
            return ExperimentConfig.model_validate_json(
                self.config_path.read_text(encoding="utf-8")
            )
        ref_now = (now_kst or datetime.now(tz=KST)).astimezone(KST)
        start = ref_now.date()
        end = start + timedelta(days=30)
        cfg = ExperimentConfig(start_date=start.isoformat(), end_date=end.isoformat())
        self.save_config(cfg)
        return cfg

    def save_config(self, config: ExperimentConfig) -> None:
        _atomic_write_text(self.config_path, config.model_dump_json(indent=2))

    def load_state(self) -> ExperimentState:
        if self.state_path.exists():
            return ExperimentState.model_validate_json(
                self.state_path.read_text(encoding="utf-8")
            )
        return ExperimentState()

    def save_state(self, state: ExperimentState) -> None:
        _atomic_write_text(self.state_path, state.model_dump_json(indent=2))

    def _build_risk_manager(self, config: ExperimentConfig | None = None) -> RiskManager:
        effective_max_order = (
            config.max_single_order_krw
            if (config is not None and config.max_single_order_krw is not None)
            else self.settings.max_single_order_krw
        )
        effective_max_pos_weight = (
            min(self.settings.max_position_weight_pct, config.per_symbol_max_weight_pct)
            if config is not None
            else self.settings.max_position_weight_pct
        )
        return RiskManager(
            max_single_order_krw=effective_max_order,
            max_daily_loss_pct=self.settings.max_daily_loss_pct,
            max_position_weight_pct=effective_max_pos_weight,
        )

    @staticmethod
    def _day_number(config: ExperimentConfig, today_iso: str) -> int:
        start_d = date.fromisoformat(config.start_date)
        cur_d = date.fromisoformat(today_iso)
        return max(1, (cur_d - start_d).days + 1)

    @staticmethod
    def _log_action(
        today: str,
        symbol: str,
        action: str,
        *,
        quantity: int = 0,
        price: float = 0.0,
        order_id: str = "",
        detail: str = "",
    ) -> TradeActionLog:
        return TradeActionLog(
            timestamp=datetime.now(tz=UTC).isoformat(),
            date=today,
            symbol=symbol,
            symbol_name=KOSPI8_NAME_MAP.get(symbol, symbol),
            action=action,
            quantity=quantity,
            price=round(price, 2),
            order_id=order_id,
            detail=detail,
        )

    async def _resolve_ref_price(
        self, broker: BrokerClient, symbol: str, fallback_close: float
    ) -> float:
        if isinstance(broker, _LIVE_DATA_BROKERS):
            try:
                price = await broker.get_reference_price(symbol)
                if price > 0:
                    return price
            except BrokerError:
                return fallback_close
        quote = broker.get_quote(symbol)
        return quote.price if quote.price > 0 else fallback_close

    async def run_trade_session(
        self,
        *,
        dry_run: bool = False,
        force_hours: bool = False,
        now_kst: datetime | None = None,
        shared_intel: GlobalIntelSnapshot | None = None,
        publish: bool = True,
    ) -> dict[str, Any]:
        """Execute one morning/intraday trading pass with ATR stops & risk validation."""
        assert_mock_only(self.settings)
        now = (now_kst or datetime.now(tz=KST)).astimezone(KST)
        today = now.date().isoformat()
        config = self.load_or_init_config(now)
        state = self.load_state()

        if today > config.end_date:
            return {
                "status": "COMPLETED",
                "date": today,
                "experiment_id": config.experiment_id,
                "message": f"30-day experiment ended on {config.end_date}.",
            }

        if not dry_run and not force_hours and not is_krx_regular_hours(now):
            return {
                "status": "OUTSIDE_MARKET_HOURS",
                "date": today,
                "time_kst": now.strftime("%H:%M:%S"),
                "strategy": config.strategy.value,
                "message": "KRX regular market hours (09:00-15:25 KST) inactive.",
            }

        broker, should_close = self._create_broker(config)
        risk = self._build_risk_manager(config)
        session_logs: list[TradeActionLog] = []

        try:
            if shared_intel is not None:
                intel = shared_intel
            elif config.use_global_intel:
                intel = await self.intel_service.get_snapshot()
            else:
                intel = GlobalIntelSnapshot(fetched_at=datetime.now(tz=UTC).isoformat())
            account = await broker.get_account_summary()
            if state.initial_equity <= 0 and account.total_equity > 0:
                state.initial_equity = account.total_equity
            if account.total_equity > state.peak_equity:
                state.peak_equity = account.total_equity

            frames_map: dict[str, pd.DataFrame] = {}
            flows_map: dict[str, InvestorFlow] = {}
            prices_map: dict[str, float] = {}

            for symbol in config.symbols:
                try:
                    candles = await broker.get_daily_candles(symbol, days=240)
                except BrokerError as exc:
                    session_logs.append(
                        self._log_action(today, symbol, "ERROR", detail=str(exc))
                    )
                    continue

                if len(candles) < 5:
                    session_logs.append(
                        self._log_action(
                            today, symbol, "SKIP", detail="Insufficient candle history"
                        )
                    )
                    continue

                df = pd.DataFrame([c.model_dump() for c in candles])
                frames_map[symbol] = df
                state.benchmark_base_prices.setdefault(symbol, float(candles[-1].close))
                ref_price = await self._resolve_ref_price(
                    broker, symbol, float(candles[-1].close)
                )
                prices_map[symbol] = ref_price

                held = next((p for p in account.positions if p.symbol == symbol), None)
                flow: InvestorFlow | None = None
                if (
                    config.use_global_intel
                    and config.use_investor_flow
                    and isinstance(broker, _LIVE_DATA_BROKERS)
                ):
                    try:
                        flow = await broker.get_investor_flow(symbol)
                    except Exception as exc:
                        logger.warning("Investor flow lookup failed for %s: %s", symbol, exc)
                        flow = None
                    if flow is not None:
                        flows_map[symbol] = flow

                decision = (
                    evaluate_symbol_intel(
                        intel,
                        symbol,
                        flow=flow,
                        held_return_pct=held.return_pct if held else None,
                    )
                    if config.use_global_intel
                    else None
                )
                stop_mult = decision.stop_multiplier if decision else 1.0
                eff_sl_mult = config.stop_loss_atr_mult * stop_mult
                eff_ts_mult = config.trailing_stop_atr_mult * stop_mult

                # 0) Optional intraday-flat EOD liquidation & new-buy cutoff
                if config.eod_flatten and _is_eod_flatten_window(now, config.eod_flatten_hhmm):
                    if held is not None and held.quantity > 0:
                        flat_key = f"{today}:{symbol}:EOD_FLATTEN"
                        if flat_key in state.executed_order_keys:
                            session_logs.append(
                                self._log_action(
                                    today,
                                    symbol,
                                    "SKIP_IDEMPOTENT",
                                    detail=f"Already executed {flat_key}",
                                )
                            )
                            continue
                        if dry_run:
                            session_logs.append(
                                self._log_action(
                                    today,
                                    symbol,
                                    "DRY_RUN_EOD_FLATTEN",
                                    quantity=held.quantity,
                                    price=ref_price,
                                    detail=(
                                        f"당일청산({config.eod_flatten_hhmm} KST~) "
                                        f"전량 청산 시뮬레이션"
                                    ),
                                )
                            )
                            continue
                        account, log_entry = await self._execute_order(
                            broker=broker,
                            risk=risk,
                            account=account,
                            today=today,
                            symbol=symbol,
                            side=OrderSide.SELL,
                            quantity=held.quantity,
                            ref_price=ref_price,
                            action_label="EOD_FLATTEN",
                            idempotency_key=flat_key,
                            state=state,
                        )
                        if log_entry.action != "BLOCKED":
                            state.position_peaks.pop(symbol, None)
                        session_logs.append(log_entry)
                        continue
                    session_logs.append(
                        self._log_action(
                            today,
                            symbol,
                            "EOD_FLAT_SKIP",
                            price=ref_price,
                            detail=(
                                f"당일청산 전략: 장 마감 전({config.eod_flatten_hhmm} KST~) "
                                f"신규 매수 생략"
                            ),
                        )
                    )
                    continue

                # 1) Protective ATR Stop-Loss / Trailing Stop & Risk-Off defensive exit
                if held is None or held.quantity <= 0:
                    if not dry_run:
                        state.position_peaks.pop(symbol, None)
                elif eff_sl_mult > 0 or eff_ts_mult > 0 or (
                    decision is not None and decision.force_defensive_exit
                ):
                    atr_s = compute_atr(df, 14)
                    atr_val = (
                        float(atr_s.iloc[-1])
                        if pd.notna(atr_s.iloc[-1]) and float(atr_s.iloc[-1]) > 0
                        else ref_price * 0.02
                    )
                    peak = max(
                        state.position_peaks.get(symbol, held.avg_price),
                        held.avg_price,
                        ref_price,
                    )
                    if not dry_run:
                        state.position_peaks[symbol] = peak
                    hard_stop = (
                        held.avg_price - eff_sl_mult * atr_val
                        if eff_sl_mult > 0
                        else -1.0
                    )
                    trail_stop = (
                        peak - eff_ts_mult * atr_val
                        if eff_ts_mult > 0
                        else -1.0
                    )
                    active_stop = max(hard_stop, trail_stop)
                    trigger_atr = active_stop > 0 and ref_price <= active_stop
                    trigger_intel = bool(decision and decision.force_defensive_exit)
                    if trigger_atr or trigger_intel:
                        sell_key = f"{today}:{symbol}:SELL"
                        if sell_key in state.executed_order_keys:
                            session_logs.append(
                                self._log_action(
                                    today,
                                    symbol,
                                    "SKIP_IDEMPOTENT",
                                    detail=f"Already executed {sell_key}",
                                )
                            )
                            continue
                        if trigger_atr:
                            stop_reason = (
                                "TRAILING_STOP"
                                if (eff_ts_mult > 0 and trail_stop >= hard_stop)
                                else "STOP_LOSS"
                            )
                        else:
                            stop_reason = "INTEL_RISK_EXIT"
                        if dry_run:
                            assert decision is not None or trigger_atr
                            detail_msg = (
                                f"Stop triggered @ {active_stop:,.0f}"
                                if trigger_atr
                                else decision.reason
                            )
                            session_logs.append(
                                self._log_action(
                                    today,
                                    symbol,
                                    f"DRY_RUN_{stop_reason}",
                                    quantity=held.quantity,
                                    price=ref_price,
                                    detail=detail_msg,
                                )
                            )
                            continue
                        account, log_entry = await self._execute_order(
                            broker=broker,
                            risk=risk,
                            account=account,
                            today=today,
                            symbol=symbol,
                            side=OrderSide.SELL,
                            quantity=held.quantity,
                            ref_price=ref_price,
                            action_label=stop_reason,
                            idempotency_key=sell_key,
                            state=state,
                        )
                        if log_entry.action != "BLOCKED":
                            state.position_peaks.pop(symbol, None)
                        session_logs.append(log_entry)
                        continue

                # 2) Evaluate strategy signal
                live_detail: str | None = None
                live_score = 0.0
                if config.strategy == StrategyName.NEWS_CATALYST:
                    news_strat = NewsCatalystStrategy(
                        short_window=config.short_window,
                        long_window=config.long_window,
                        buy_threshold=config.news_buy_threshold,
                        sell_threshold=config.news_sell_threshold,
                        news_weight=config.news_weight,
                        flow_weight=config.flow_weight,
                        global_weight=config.global_weight,
                        price_weight=config.price_weight,
                    )
                    if config.use_global_intel:
                        penalty = state.symbol_cooldown_penalties.get(symbol, 0.0)
                        latest_signal, live_score, live_detail = news_strat.evaluate_live_signal(
                            df, intel, symbol, flow=flow, score_penalty=penalty
                        )
                    else:
                        signals = news_strat.generate_signals(df)
                        latest_signal = int(signals.iloc[-1])
                else:
                    bt_req = _to_backtest_request(config, symbol=symbol, days=len(df))
                    strategy = create_strategy(bt_req)
                    signals = strategy.generate_signals(df)
                    latest_signal = int(signals.iloc[-1])

                if latest_signal == 0:
                    session_logs.append(
                        self._log_action(
                            today,
                            symbol,
                            "HOLD",
                            price=ref_price,
                            detail=live_detail or f"No signal ({config.strategy.value})",
                        )
                    )
                    continue

                if latest_signal == 1:
                    if (
                        config.eod_flatten
                        and config.eod_entry_cutoff_hhmm
                        and _is_eod_flatten_window(now, config.eod_entry_cutoff_hhmm)
                    ):
                        session_logs.append(
                            self._log_action(
                                today,
                                symbol,
                                "EOD_CUTOFF_SKIP",
                                price=ref_price,
                                detail=(
                                    f"당일청산 신규 진입 마감({config.eod_entry_cutoff_hhmm} KST~) "
                                    f"매수 보류"
                                ),
                            )
                        )
                        continue
                    sell_today_key = f"{today}:{symbol}:SELL"
                    if sell_today_key in state.executed_order_keys:
                        session_logs.append(
                            self._log_action(
                                today,
                                symbol,
                                "SKIP_STOPPED_TODAY",
                                price=ref_price,
                                detail="당일 손절/청산 이력으로 동일 종목 재진입 차단",
                            )
                        )
                        continue
                    is_scale_in = held is not None and held.quantity > 0
                    if is_scale_in and not config.allow_scale_in:
                        session_logs.append(
                            self._log_action(
                                today,
                                symbol,
                                "SKIP_ALREADY_HELD",
                                price=ref_price,
                                detail=f"Holding {held.quantity} shares",
                            )
                        )
                        continue
                    buy_key = f"{today}:{symbol}:TOPUP" if is_scale_in else f"{today}:{symbol}:BUY"
                    if buy_key in state.executed_order_keys:
                        session_logs.append(
                            self._log_action(
                                today,
                                symbol,
                                "SKIP_IDEMPOTENT",
                                detail=f"Already executed {buy_key}",
                            )
                        )
                        continue
                    effective_trend_win = (
                        min(config.trend_ma_window, 20)
                        if config.strategy == StrategyName.NEWS_CATALYST
                        else config.trend_ma_window
                    )
                    if config.use_regime_filter:
                        regime_sma = compute_sma(df["close"], effective_trend_win)
                        latest_sma = regime_sma.iloc[-1]
                        if pd.notna(latest_sma) and ref_price < float(latest_sma):
                            session_logs.append(
                                self._log_action(
                                    today,
                                    symbol,
                                    "REGIME_BLOCKED",
                                    price=ref_price,
                                    detail=(
                                        f"Close {ref_price:,.0f} < SMA"
                                        f"{effective_trend_win} {float(latest_sma):,.0f}"
                                    ),
                                )
                            )
                            continue

                    if decision is not None and not decision.allow_buy:
                        session_logs.append(
                            self._log_action(
                                today,
                                symbol,
                                "INTEL_BLOCKED",
                                price=ref_price,
                                detail=decision.reason,
                            )
                        )
                        continue

                    has_live_news_intel = (
                        config.use_global_intel
                        and not intel.degraded
                        and (
                            bool(intel.macro_indicators)
                            or bool(intel.headlines)
                            or bool(intel.symbol_news)
                        )
                    )
                    if config.strategy == StrategyName.NEWS_CATALYST and has_live_news_intel:
                        base_px = 0.0
                        if (
                            state.latest_premarket_plan is not None
                            and state.latest_premarket_plan.date == today
                        ):
                            for item in (
                                state.latest_premarket_plan.buy_candidates
                                + state.latest_premarket_plan.watch_list
                                + state.latest_premarket_plan.avoid_or_sell_list
                            ):
                                if item.symbol == symbol and item.current_price > 0:
                                    base_px = item.current_price
                                    break
                        if base_px <= 0 and len(df) >= 2:
                            base_px = float(df["close"].iloc[-2])
                        if base_px > 0:
                            chase_pct = (ref_price / base_px - 1.0) * 100.0
                            conviction_thr = config.news_buy_threshold + 0.08
                            if (
                                chase_pct >= config.max_intraday_chase_pct
                                and live_score < conviction_thr
                            ):
                                session_logs.append(
                                    self._log_action(
                                        today,
                                        symbol,
                                        "CHASE_BLOCKED",
                                        price=ref_price,
                                        detail=(
                                            f"장중 급등 추격 방지: 기준가 대비 "
                                            f"+{chase_pct:.2f}% · 종합 {live_score:+.2f} "
                                            f"< 확신기준 {conviction_thr:+.2f}"
                                        ),
                                    )
                                )
                                continue

                    vol_s = df["close"].astype(float).pct_change().rolling(
                        20, min_periods=10
                    ).std(ddof=1) * math.sqrt(252.0)
                    realized_vol = (
                        float(vol_s.iloc[-1])
                        if pd.notna(vol_s.iloc[-1]) and float(vol_s.iloc[-1]) > 0
                        else 0.25
                    )
                    if config.target_volatility_pct > 0:
                        alloc = min(
                            1.0,
                            max(
                                0.25,
                                (config.target_volatility_pct / 100.0)
                                / max(realized_vol, 0.05),
                            ),
                        )
                    else:
                        alloc = 1.0
                    intel_mult = decision.size_multiplier if decision else 1.0
                    if decision is not None and decision.allow_buy and intel.regime == "CAUTION":
                        intel_mult = max(intel_mult, config.caution_size_multiplier)
                    effective_max_order = (
                        config.max_single_order_krw
                        if config.max_single_order_krw is not None
                        else self.settings.max_single_order_krw
                    )
                    target_notional = min(
                        effective_max_order,
                        account.total_equity
                        * (config.per_symbol_max_weight_pct / 100.0)
                        * alloc
                        * intel_mult,
                    )
                    if is_scale_in and held is not None:
                        gap = target_notional - held.market_value
                        if (
                            held.market_value >= target_notional * 0.65
                            or gap < target_notional * 0.35
                            or gap < ref_price
                        ):
                            session_logs.append(
                                self._log_action(
                                    today,
                                    symbol,
                                    "SKIP_ALREADY_HELD",
                                    price=ref_price,
                                    detail=f"Holding {held.quantity} shares (near target)",
                                )
                            )
                            continue
                        order_notional = min(gap, effective_max_order, account.cash * 0.95)
                    else:
                        order_notional = min(target_notional, account.cash * 0.95)

                    qty = int(order_notional // ref_price) if ref_price > 0 else 0
                    if qty <= 0:
                        session_logs.append(
                            self._log_action(
                                today,
                                symbol,
                                "SKIP_ZERO_QTY",
                                price=ref_price,
                                detail=f"Target notional {order_notional:,.0f} < share price",
                            )
                        )
                        continue

                    if dry_run:
                        detail_buy = f"Vol {realized_vol:.1%}, alloc {alloc:.2f}"
                        if live_detail:
                            detail_buy = f"{detail_buy} · {live_detail}"
                        session_logs.append(
                            self._log_action(
                                today,
                                symbol,
                                "DRY_RUN_BUY",
                                quantity=qty,
                                price=ref_price,
                                detail=detail_buy,
                            )
                        )
                        continue

                    account, log_entry = await self._execute_order(
                        broker=broker,
                        risk=risk,
                        account=account,
                        today=today,
                        symbol=symbol,
                        side=OrderSide.BUY,
                        quantity=qty,
                        ref_price=ref_price,
                        action_label="ORDER_BUY",
                        idempotency_key=buy_key,
                        state=state,
                    )
                    if log_entry.action == "ORDER_BUY":
                        state.position_peaks[symbol] = max(
                            state.position_peaks.get(symbol, 0.0), ref_price, log_entry.price
                        )
                        if live_detail:
                            log_entry.detail = f"{log_entry.detail} · {live_detail}"
                    session_logs.append(log_entry)
                else:
                    if held is None or held.quantity <= 0:
                        session_logs.append(
                            self._log_action(
                                today,
                                symbol,
                                "SKIP_SELL",
                                price=ref_price,
                                detail=live_detail or "No position held",
                            )
                        )
                        continue
                    sell_key = f"{today}:{symbol}:SELL"
                    if sell_key in state.executed_order_keys:
                        session_logs.append(
                            self._log_action(
                                today,
                                symbol,
                                "SKIP_IDEMPOTENT",
                                detail=f"Already executed {sell_key}",
                            )
                        )
                        continue
                    if dry_run:
                        session_logs.append(
                            self._log_action(
                                today,
                                symbol,
                                "DRY_RUN_SELL",
                                quantity=held.quantity,
                                price=ref_price,
                                detail=live_detail or "Signal exit simulation",
                            )
                        )
                        continue
                    account, log_entry = await self._execute_order(
                        broker=broker,
                        risk=risk,
                        account=account,
                        today=today,
                        symbol=symbol,
                        side=OrderSide.SELL,
                        quantity=held.quantity,
                        ref_price=ref_price,
                        action_label="ORDER_SELL",
                        idempotency_key=sell_key,
                        state=state,
                    )
                    if log_entry.action == "ORDER_SELL":
                        state.position_peaks.pop(symbol, None)
                        if live_detail:
                            log_entry.detail = f"{log_entry.detail} · {live_detail}"
                    session_logs.append(log_entry)

            publish_result: dict[str, Any] | None = None
            if not dry_run:
                significant_actions = {
                    "ORDER_BUY",
                    "ORDER_SELL",
                    "STOP_LOSS",
                    "TRAILING_STOP",
                    "INTEL_RISK_EXIT",
                    "EOD_FLATTEN",
                    "EOD_CUTOFF_SKIP",
                    "EOD_FLAT_SKIP",
                    "SKIP_STOPPED_TODAY",
                    "BLOCKED",
                    "CHASE_BLOCKED",
                    "INTEL_BLOCKED",
                    "REGIME_BLOCKED",
                }
                updated_symbols = {log.symbol for log in session_logs}
                preserved_logs = [
                    existing
                    for existing in state.trade_logs
                    if not (
                        existing.date == today
                        and existing.symbol in updated_symbols
                        and existing.action not in significant_actions
                    )
                ]
                preserved_logs.extend(session_logs)
                state.trade_logs = preserved_logs[-500:]
                self.save_state(state)
                today_actions = [log for log in state.trade_logs if log.date == today]
                if publish:
                    pub_snap = self._compose_published_snapshot(
                        today=today,
                        session_type="trade",
                        config=config,
                        state=state,
                        account=account,
                        intel=intel,
                        frames=frames_map,
                        flows=flows_map,
                        ref_prices=prices_map,
                        today_actions=today_actions,
                    )
                    publish_result = await self.report_store.publish_snapshot(pub_snap)

            return {
                "status": "DRY_RUN" if dry_run else "EXECUTED",
                "date": today,
                "day_number": self._day_number(config, today),
                "strategy": config.strategy.value,
                "account_equity": account.total_equity,
                "cash": account.cash,
                "global_intel": {
                    "regime": intel.regime,
                    "combined_score": intel.combined_score,
                    "buy_size_multiplier": intel.buy_size_multiplier,
                    "tighten_stops": intel.tighten_stops,
                    "risk_off_reasons": intel.risk_off_reasons,
                    "macro_indicators": [m.model_dump() for m in intel.macro_indicators],
                    "top_headlines": [h.model_dump() for h in intel.headlines[:3]],
                    "symbol_news": {k: v.model_dump() for k, v in intel.symbol_news.items()},
                },
                "actions": [log.model_dump() for log in session_logs],
                "publish": publish_result,
            }
        finally:
            if should_close and isinstance(broker, _LIVE_DATA_BROKERS):
                await broker.aclose()

    async def _execute_order(
        self,
        *,
        broker: BrokerClient,
        risk: RiskManager,
        account: AccountSummary,
        today: str,
        symbol: str,
        side: OrderSide,
        quantity: int,
        ref_price: float,
        action_label: str,
        idempotency_key: str,
        state: ExperimentState,
    ) -> tuple[AccountSummary, TradeActionLog]:
        open_orders = await broker.list_orders()
        client_order_id = f"exp-{today.replace('-', '')}-{symbol}-{uuid4().hex[:6]}"
        order = OrderRequest(
            symbol=symbol,
            side=side,
            order_type=OrderType.MARKET,
            quantity=quantity,
            client_order_id=client_order_id,
        )
        try:
            risk.validate_order(
                order,
                reference_price=ref_price,
                account=account,
                open_orders=open_orders,
            )
            record = await broker.place_order(order)
            risk.record_client_order_id(client_order_id)
            state.executed_order_keys.append(idempotency_key)
            state.executed_order_keys = state.executed_order_keys[-1000:]
            self.save_state(state)
            updated_account = await broker.get_account_summary()
            fill_px = record.filled_price if record.filled_price > 0 else ref_price
            return updated_account, self._log_action(
                today,
                symbol,
                action_label,
                quantity=quantity,
                price=fill_px,
                order_id=record.order_id,
                detail=record.message,
            )
        except (RiskViolationError, BrokerError) as exc:
            return account, self._log_action(
                today,
                symbol,
                "BLOCKED",
                quantity=quantity,
                price=ref_price,
                detail=str(exc),
            )

    def _aggregate_universe_wf(
        self,
        engine: BacktestEngine,
        frames: dict[str, pd.DataFrame],
        config: ExperimentConfig,
        target_strategy: StrategyName,
    ) -> tuple[dict[str, Any], dict[str, float | int | bool]]:
        results: list[WalkForwardResult] = []
        last_fold_params: list[dict[str, float | int | bool]] = []
        for sym, df in frames.items():
            if len(df) < 90:
                continue
            wf_req = WalkForwardRequest(
                symbol=sym,
                strategy=target_strategy,
                days=len(df),
                n_splits=3,
                short_window=config.short_window,
                long_window=config.long_window,
                rsi_period=config.rsi_period,
                rsi_oversold=config.rsi_oversold,
                rsi_overbought=config.rsi_overbought,
                breakout_k=config.breakout_k,
                use_noise_filter=config.use_noise_filter,
                momentum_window=config.momentum_window,
                trend_ma_window=config.trend_ma_window,
                use_regime_filter=config.use_regime_filter,
                stop_loss_atr_mult=config.stop_loss_atr_mult,
                trailing_stop_atr_mult=config.trailing_stop_atr_mult,
                target_volatility_pct=config.target_volatility_pct,
            )
            wf = engine.run_walk_forward(df, wf_req)
            results.append(wf)
            if wf.folds:
                last_fold_params.append(wf.folds[-1].selected_params)

        if not results:
            return (
                {
                    "strategy": target_strategy.value,
                    "avg_is_sharpe": 0.0,
                    "avg_oos_sharpe": 0.0,
                    "avg_oos_return_pct": 0.0,
                    "worst_oos_mdd_pct": 0.0,
                    "overfit_risk": "HIGH",
                },
                {},
            )

        avg_is = sum(r.avg_in_sample_sharpe for r in results) / len(results)
        avg_oos = sum(r.avg_out_of_sample_sharpe for r in results) / len(results)
        avg_ret = sum(r.combined_oos_return_pct for r in results) / len(results)
        worst_mdd = max(r.worst_oos_mdd_pct for r in results)
        risk_counts = Counter(r.overfit_risk for r in results)
        if risk_counts["HIGH"] >= len(results) / 2 or avg_oos <= 0.0:
            consensus_risk = "HIGH"
        elif avg_oos >= 0.5 and avg_ret > 0.0:
            consensus_risk = "LOW"
        else:
            consensus_risk = "MODERATE"

        consensus_params: dict[str, float | int | bool] = {}
        if last_fold_params:
            keys = sorted({k for p in last_fold_params for k in p})
            for k in keys:
                vals = [p[k] for p in last_fold_params if k in p]
                if not vals:
                    continue
                if isinstance(vals[0], bool):
                    true_cnt = sum(1 for v in vals if v is True)
                    consensus_params[k] = true_cnt >= len(vals) / 2
                elif all(isinstance(v, int) and not isinstance(v, bool) for v in vals):
                    consensus_params[k] = int(round(statistics.median([int(v) for v in vals])))
                else:
                    consensus_params[k] = round(
                        float(statistics.median([float(v) for v in vals])), 2
                    )

        return (
            {
                "strategy": target_strategy.value,
                "avg_is_sharpe": round(avg_is, 2),
                "avg_oos_sharpe": round(avg_oos, 2),
                "avg_oos_return_pct": round(avg_ret, 2),
                "worst_oos_mdd_pct": round(worst_mdd, 2),
                "overfit_risk": consensus_risk,
            },
            consensus_params,
        )

    def _apply_guarded_tuning(
        self,
        *,
        today: str,
        config: ExperimentConfig,
        state: ExperimentState,
        daily_return_pct: float,
        mdd_pct: float,
        ranked_strategies: list[dict[str, Any]],
        cur_wf: dict[str, Any],
        cur_params: dict[str, float | int | bool],
        top_wf: dict[str, Any],
        top_params: dict[str, float | int | bool],
        intel_regime: str = "NEUTRAL",
        intel_combined_score: float = 0.0,
        post_mortem: DailyPostMortem | None = None,
        post_mortem_updates: dict[str, dict[str, Any]] | None = None,
    ) -> TuningRecord:
        prev_strategy = config.strategy
        changes: dict[str, dict[str, Any]] = {}

        if not config.auto_tune or (
            not ranked_strategies and config.strategy != StrategyName.NEWS_CATALYST
        ):
            return TuningRecord(
                date=today,
                action="KEEP",
                previous_strategy=prev_strategy,
                new_strategy=config.strategy,
                reason="자동 튜닝 비활성화 또는 비교 데이터 부족으로 기존 설정을 유지합니다.",
                evidence_oos_sharpe=float(cur_wf.get("avg_oos_sharpe", 0.0)),
                evidence_overfit_risk=str(cur_wf.get("overfit_risk", "HIGH")),
            )

        # Rule 1: Drawdown defense tightening (avoid infinite runaway while flat)
        prev_was_defense = bool(
            state.tuning_history and state.tuning_history[-1].action == "DEFENSE_TIGHTEN"
        )
        if daily_return_pct <= -2.0 or (
            mdd_pct >= 5.0 and not (prev_was_defense and daily_return_pct > -0.5)
        ):
            new_vol = max(10.0, config.target_volatility_pct - 2.0)
            new_sl = max(1.5, min(config.stop_loss_atr_mult, 1.5))
            if new_vol != config.target_volatility_pct:
                changes["target_volatility_pct"] = {
                    "from": config.target_volatility_pct,
                    "to": new_vol,
                }
                config.target_volatility_pct = new_vol
            if new_sl != config.stop_loss_atr_mult:
                changes["stop_loss_atr_mult"] = {
                    "from": config.stop_loss_atr_mult,
                    "to": new_sl,
                }
                config.stop_loss_atr_mult = new_sl
            if not config.use_regime_filter:
                changes["use_regime_filter"] = {"from": False, "to": True}
                config.use_regime_filter = True
            if config.strategy == StrategyName.NEWS_CATALYST:
                new_thr = min(0.40, round(config.news_buy_threshold + 0.04, 2))
                if new_thr != config.news_buy_threshold:
                    changes["news_buy_threshold"] = {
                        "from": config.news_buy_threshold,
                        "to": new_thr,
                    }
                    config.news_buy_threshold = new_thr

            return TuningRecord(
                date=today,
                action="DEFENSE_TIGHTEN" if changes else "KEEP",
                previous_strategy=prev_strategy,
                new_strategy=config.strategy,
                changes=changes,
                reason=(
                    f"손실/낙폭 방어 발동 (MDD {mdd_pct:.2f}%, 일간 {daily_return_pct:+.2f}%): "
                    f"변동성 타겟·ATR 손절·진입 기준을 보수적으로 축소했습니다."
                ),
                evidence_oos_sharpe=float(cur_wf.get("avg_oos_sharpe", 0.0)),
                evidence_overfit_risk=str(cur_wf.get("overfit_risk", "MODERATE")),
            )

        # Rule 2 (News-First Adaptive Tuning): apply EOD post-mortem calibration + regime guards
        if config.strategy == StrategyName.NEWS_CATALYST:
            cur_oos_sharpe = float(cur_wf.get("avg_oos_sharpe", 0.0))
            cur_risk = str(cur_wf.get("overfit_risk", "MODERATE"))
            orig_thr = config.news_buy_threshold
            if post_mortem_updates:
                for key in (
                    "news_weight",
                    "flow_weight",
                    "global_weight",
                    "price_weight",
                    "news_buy_threshold",
                ):
                    diff = post_mortem_updates.get(key)
                    if diff is not None and hasattr(config, key):
                        old_v = getattr(config, key)
                        new_v = float(diff["to"])
                        if new_v != old_v:
                            setattr(config, key, new_v)
                            changes[key] = {"from": old_v, "to": new_v}

            if intel_regime == "RISK_OFF" or (
                intel_regime == "CAUTION" and intel_combined_score <= -0.20
            ):
                new_thr = max(
                    config.news_buy_threshold,
                    min(0.24, round(config.news_buy_threshold + 0.02, 2)),
                )
                new_sl = min(config.stop_loss_atr_mult, 1.8)
                if new_thr != config.news_buy_threshold:
                    config.news_buy_threshold = new_thr
                    if new_thr != orig_thr:
                        changes["news_buy_threshold"] = {"from": orig_thr, "to": new_thr}
                    else:
                        changes.pop("news_buy_threshold", None)
                if new_sl != config.stop_loss_atr_mult:
                    changes["stop_loss_atr_mult"] = {
                        "from": config.stop_loss_atr_mult,
                        "to": new_sl,
                    }
                    config.stop_loss_atr_mult = new_sl
            elif (
                intel_regime in {"NEUTRAL", "RISK_ON"}
                and daily_return_pct >= 0.0
                and (
                    config.news_buy_threshold > (0.20 if intel_regime == "RISK_ON" else 0.22)
                    or config.stop_loss_atr_mult < 2.0
                )
            ):
                floor_thr = 0.20 if intel_regime == "RISK_ON" else 0.22
                new_thr = max(floor_thr, round(config.news_buy_threshold - 0.02, 2))
                new_sl = (
                    min(2.0, round(config.stop_loss_atr_mult + 0.1, 2))
                    if config.stop_loss_atr_mult < 2.0
                    else config.stop_loss_atr_mult
                )
                if new_thr != config.news_buy_threshold:
                    config.news_buy_threshold = new_thr
                    if new_thr != orig_thr:
                        changes["news_buy_threshold"] = {"from": orig_thr, "to": new_thr}
                    else:
                        changes.pop("news_buy_threshold", None)
                if new_sl != config.stop_loss_atr_mult:
                    changes["stop_loss_atr_mult"] = {
                        "from": config.stop_loss_atr_mult,
                        "to": new_sl,
                    }
                    config.stop_loss_atr_mult = new_sl

            if changes:
                pm_note = ""
                if post_mortem is not None:
                    spread_txt = (
                        f", 스프레드 {post_mortem.selection_spread_pct:+.2f}%p"
                        if post_mortem.selection_spread_pct is not None
                        else ""
                    )
                    pm_note = (
                        f"당일 사후평가 등급 {post_mortem.overall_grade} "
                        f"(적중률 {post_mortem.hit_rate_pct:.1f}%{spread_txt}) 및 "
                    )
                return TuningRecord(
                    date=today,
                    action="TUNE_PARAMS",
                    previous_strategy=prev_strategy,
                    new_strategy=config.strategy,
                    changes=changes,
                    reason=(
                        f"{pm_note}매크로({intel_regime}, {intel_combined_score:+.2f})를 반영해 "
                        f"익일 팩터 가중치·진입 기준을 자동 보정했습니다."
                    ),
                    evidence_oos_sharpe=cur_oos_sharpe,
                    evidence_overfit_risk=cur_risk,
                )

            pm_keep_note = (
                f" — 사후평가 등급 {post_mortem.overall_grade} "
                f"(적중률 {post_mortem.hit_rate_pct:.1f}%)"
                if post_mortem is not None
                else ""
            )
            return TuningRecord(
                date=today,
                action="KEEP",
                previous_strategy=prev_strategy,
                new_strategy=config.strategy,
                reason=(
                    f"최신 뉴스·수급 주도형(`news_catalyst`) 유지{pm_keep_note} · 실시간 뉴스/수급 "
                    f"({intel_regime}, {intel_combined_score:+.2f}) 및 최근 "
                    f"{config.learning_window_days}일 단기 추세 점검 완료."
                ),
                evidence_oos_sharpe=cur_oos_sharpe,
                evidence_overfit_risk=cur_risk,
            )

        # Rule 2: Guarded strategy switch (cooldown + non-HIGH OOS + >= +0.25 OOS Sharpe gain)
        top_strategy = StrategyName(str(ranked_strategies[0]["strategy"]))
        cooldown_ok = True
        if state.last_strategy_switch_date:
            days_since = (
                date.fromisoformat(today) - date.fromisoformat(state.last_strategy_switch_date)
            ).days
            cooldown_ok = days_since >= config.min_days_between_strategy_switch

        cur_oos_sharpe = float(cur_wf.get("avg_oos_sharpe", 0.0))
        top_oos_sharpe = float(top_wf.get("avg_oos_sharpe", 0.0))
        top_risk = str(top_wf.get("overfit_risk", "HIGH"))

        if (
            cooldown_ok
            and intel_regime != "RISK_OFF"
            and top_strategy != config.strategy
            and top_risk != "HIGH"
            and top_oos_sharpe >= cur_oos_sharpe + 0.25
        ):
            changes["strategy"] = {"from": config.strategy.value, "to": top_strategy.value}
            config.strategy = top_strategy
            state.last_strategy_switch_date = today
            self._apply_param_updates(config, top_params, changes)
            return TuningRecord(
                date=today,
                action="SWITCH_STRATEGY",
                previous_strategy=prev_strategy,
                new_strategy=config.strategy,
                changes=changes,
                reason=(
                    f"8종목 Walk-Forward 검증 통과 ({top_strategy.value}: OOS 샤프 "
                    f"{top_oos_sharpe:.2f} vs 기존 {cur_oos_sharpe:.2f}, 위험 {top_risk})로 "
                    f"전략을 전환했습니다."
                ),
                evidence_oos_sharpe=top_oos_sharpe,
                evidence_overfit_risk=top_risk,
            )

        # Rule 3: Bounded parameter tuning for current strategy if OOS passes
        cur_risk = str(cur_wf.get("overfit_risk", "HIGH"))
        if cur_risk != "HIGH" and cur_oos_sharpe > 0.0 and cur_params:
            self._apply_param_updates(config, cur_params, changes)
            if changes:
                return TuningRecord(
                    date=today,
                    action="TUNE_PARAMS",
                    previous_strategy=prev_strategy,
                    new_strategy=config.strategy,
                    changes=changes,
                    reason=(
                        f"현 전략({config.strategy.value}) OOS 샤프 {cur_oos_sharpe:.2f} "
                        f"({cur_risk}) 검증 하에 컨센서스 파라미터를 미세 조정했습니다."
                    ),
                    evidence_oos_sharpe=cur_oos_sharpe,
                    evidence_overfit_risk=cur_risk,
                )

        # Rule 4: Keep current config (avoid overfitting / whipsaw)
        reason = (
            f"기존 설정 유지 — 현 OOS 샤프 {cur_oos_sharpe:.2f}({cur_risk}), "
            f"1위 후보({top_strategy.value}) OOS 샤프 {top_oos_sharpe:.2f}({top_risk})."
        )
        if not cooldown_ok:
            reason += f" 전략 교체 쿨다운({config.min_days_between_strategy_switch}일) 대기 중."
        elif intel_regime == "RISK_OFF" and top_strategy != config.strategy:
            reason += " 글로벌 매크로 RISK_OFF 국면으로 공격적 전략 교체를 보류했습니다."
        elif top_strategy != config.strategy and top_risk == "HIGH":
            reason += " 과최적화 위험(HIGH) 전략으로의 교체를 차단했습니다."
        return TuningRecord(
            date=today,
            action="KEEP",
            previous_strategy=prev_strategy,
            new_strategy=config.strategy,
            reason=reason,
            evidence_oos_sharpe=cur_oos_sharpe,
            evidence_overfit_risk=cur_risk,
        )

    @staticmethod
    def _apply_param_updates(
        config: ExperimentConfig,
        params: dict[str, float | int | bool],
        changes: dict[str, dict[str, Any]],
    ) -> None:
        bounds: dict[str, tuple[float, float]] = {
            "breakout_k": (0.3, 0.8),
            "short_window": (3, 30),
            "long_window": (12, 90),
            "momentum_window": (20, 120),
            "trend_ma_window": (20, 120),
            "rsi_oversold": (20.0, 45.0),
            "rsi_overbought": (60.0, 80.0),
        }
        candidate_short = int(params.get("short_window", config.short_window))
        candidate_long = int(params.get("long_window", config.long_window))
        if candidate_short >= candidate_long:
            return

        for key, raw_val in params.items():
            if not hasattr(config, key):
                continue
            if isinstance(raw_val, bool):
                if getattr(config, key) != raw_val:
                    changes[key] = {"from": getattr(config, key), "to": raw_val}
                    setattr(config, key, raw_val)
            elif key in bounds:
                lo, hi = bounds[key]
                cur_val = getattr(config, key)
                if isinstance(cur_val, int) and not isinstance(cur_val, bool):
                    clamped: int | float = int(max(lo, min(hi, round(float(raw_val)))))
                else:
                    clamped = round(max(float(lo), min(float(hi), float(raw_val))), 2)
                if cur_val != clamped:
                    changes[key] = {"from": cur_val, "to": clamped}
                    setattr(config, key, clamped)

    async def run_review_and_improve(
        self,
        *,
        now_kst: datetime | None = None,
        shared_intel: GlobalIntelSnapshot | None = None,
        publish: bool = True,
    ) -> dict[str, Any]:
        """Evaluate EOD PnL, verify 8 stocks via Walk-Forward, tune safely, and write report."""
        assert_mock_only(self.settings)
        now = (now_kst or datetime.now(tz=KST)).astimezone(KST)
        today = now.date().isoformat()
        config = self.load_or_init_config(now)
        state = self.load_state()
        broker, should_close = self._create_broker(config)
        engine = BacktestEngine()

        try:
            if shared_intel is not None:
                intel = shared_intel
            elif config.use_global_intel:
                intel = await self.intel_service.get_snapshot()
            else:
                intel = GlobalIntelSnapshot(fetched_at=datetime.now(tz=UTC).isoformat())
            account = await broker.get_account_summary()
            if state.initial_equity <= 0 and account.total_equity > 0:
                state.initial_equity = account.total_equity
            if account.total_equity > state.peak_equity:
                state.peak_equity = account.total_equity

            frames: dict[str, pd.DataFrame] = {}
            flows: dict[str, InvestorFlow] = {}
            ref_prices: dict[str, float] = {}
            bm_returns: list[float] = []
            for sym in config.symbols:
                try:
                    candles = await broker.get_daily_candles(sym, days=240)
                except BrokerError:
                    continue
                if not candles:
                    continue
                df = pd.DataFrame([c.model_dump() for c in candles])
                frames[sym] = df
                latest_close = float(candles[-1].close)
                ref_price = await self._resolve_ref_price(broker, sym, latest_close)
                ref_prices[sym] = ref_price
                base_p = state.benchmark_base_prices.setdefault(sym, latest_close)
                if base_p > 0:
                    bm_returns.append((ref_price / base_p - 1.0) * 100.0)
                if (
                    config.use_global_intel
                    and config.use_investor_flow
                    and isinstance(broker, _LIVE_DATA_BROKERS)
                ):
                    flow = await broker.get_investor_flow(sym)
                    if flow is not None:
                        flows[sym] = flow

            prior_snapshots = [s for s in state.daily_snapshots if s.date < today]
            prev_equity = (
                prior_snapshots[-1].total_equity
                if prior_snapshots
                else (state.initial_equity or account.total_equity)
            )
            daily_return_pct = (
                (account.total_equity - prev_equity) / prev_equity * 100.0
                if prev_equity > 0
                else 0.0
            )
            cum_return_pct = (
                (account.total_equity - state.initial_equity) / state.initial_equity * 100.0
                if state.initial_equity > 0
                else 0.0
            )
            benchmark_cum_pct = sum(bm_returns) / len(bm_returns) if bm_returns else 0.0
            alpha_pct = cum_return_pct - benchmark_cum_pct
            mdd_pct = (
                (state.peak_equity - account.total_equity) / state.peak_equity * 100.0
                if state.peak_equity > 0
                else 0.0
            )

            if not config.auto_tune and not publish:
                ranked_strategies: list[dict[str, Any]] = []
                cur_wf: dict[str, Any] = {
                    "strategy": config.strategy.value,
                    "avg_is_sharpe": 0.0,
                    "avg_oos_sharpe": 0.0,
                    "overfit_risk": "N/A",
                }
                cur_params: dict[str, float | int | bool] = {}
                top_wf: dict[str, Any] = dict(cur_wf)
                top_params: dict[str, float | int | bool] = {}
            else:
                # Aggregate recent-window 4-strategy reference across KOSPI 8 universe
                recent_frames: dict[str, pd.DataFrame] = {}
                wf_frames: dict[str, pd.DataFrame] = {}
                wf_len = max(95, config.learning_window_days + 35)
                for sym, df in frames.items():
                    recent_frames[sym] = df.tail(config.learning_window_days).reset_index(
                        drop=True
                    )
                    wf_frames[sym] = df.tail(wf_len).reset_index(drop=True)

                strat_buckets: dict[StrategyName, list[Any]] = defaultdict(list)
                for sym, recent_df in recent_frames.items():
                    if len(recent_df) < 60:
                        continue
                    cmp_res = engine.compare_strategies(
                        recent_df,
                        StrategyCompareRequest(
                            symbol=sym,
                            days=len(recent_df),
                            use_regime_filter=config.use_regime_filter,
                            stop_loss_atr_mult=config.stop_loss_atr_mult,
                            trailing_stop_atr_mult=config.trailing_stop_atr_mult,
                            target_volatility_pct=config.target_volatility_pct,
                        ),
                    )
                    for entry in cmp_res.entries:
                        strat_buckets[entry.strategy].append(entry)

                ranked_strategies = []
                for strat, entries in strat_buckets.items():
                    n = len(entries)
                    ranked_strategies.append(
                        {
                            "strategy": strat.value,
                            "label": STRATEGY_LABELS[strat],
                            "avg_return_pct": round(
                                sum(e.total_return_pct for e in entries) / n, 2
                            ),
                            "avg_excess_pct": round(
                                sum(e.excess_return_pct for e in entries) / n, 2
                            ),
                            "avg_mdd_pct": round(
                                sum(e.max_drawdown_pct for e in entries) / n, 2
                            ),
                            "avg_sharpe": round(sum(e.sharpe_ratio for e in entries) / n, 2),
                            "avg_score": round(sum(e.score for e in entries) / n, 3),
                        }
                    )
                ranked_strategies.sort(key=lambda r: r["avg_score"], reverse=True)

                cur_wf, cur_params = self._aggregate_universe_wf(
                    engine, wf_frames, config, config.strategy
                )
                if ranked_strategies and ranked_strategies[0]["strategy"] != config.strategy.value:
                    top_strat = StrategyName(str(ranked_strategies[0]["strategy"]))
                    top_wf, top_params = self._aggregate_universe_wf(
                        engine, wf_frames, config, top_strat
                    )
                else:
                    top_wf, top_params = cur_wf, cur_params

            today_actions = [log for log in state.trade_logs if log.date == today]
            premarket_plan_for_today = (
                state.latest_premarket_plan
                if state.latest_premarket_plan is not None
                and state.latest_premarket_plan.date == today
                else None
            )
            evaluations_eod = self._build_symbol_evaluations(
                config=config,
                intel=intel,
                frames=frames,
                flows=flows,
                ref_prices=ref_prices,
                today_actions=today_actions,
                score_penalties=state.symbol_cooldown_penalties,
            )
            eval_config = config.model_copy(deep=True)
            post_mortem, pm_param_updates, symbol_penalties = evaluate_daily_post_mortem(
                today=today,
                day_number=self._day_number(config, today),
                config=config,
                premarket_plan=premarket_plan_for_today,
                today_logs=today_actions,
                ref_prices=ref_prices,
                frames=frames,
                intel_eod=intel,
                flows_eod=flows,
                evaluations_eod=evaluations_eod,
            )

            tuning = self._apply_guarded_tuning(
                today=today,
                config=config,
                state=state,
                daily_return_pct=round(daily_return_pct, 2),
                mdd_pct=round(mdd_pct, 2),
                ranked_strategies=ranked_strategies,
                cur_wf=cur_wf,
                cur_params=cur_params,
                top_wf=top_wf,
                top_params=top_params,
                intel_regime=intel.regime,
                intel_combined_score=intel.combined_score,
                post_mortem=post_mortem,
                post_mortem_updates=pm_param_updates,
            )

            trades_today = sum(
                1
                for log in state.trade_logs
                if log.date == today
                and log.action
                in {
                    "ORDER_BUY",
                    "ORDER_SELL",
                    "STOP_LOSS",
                    "TRAILING_STOP",
                    "INTEL_RISK_EXIT",
                    "EOD_FLATTEN",
                }
            )
            snapshot = DailySnapshot(
                date=today,
                day_number=self._day_number(config, today),
                strategy=tuning.previous_strategy,
                total_equity=round(account.total_equity, 2),
                cash=round(account.cash, 2),
                unrealized_pnl=round(account.unrealized_pnl, 2),
                daily_return_pct=round(daily_return_pct, 2),
                cumulative_return_pct=round(cum_return_pct, 2),
                benchmark_cum_return_pct=round(benchmark_cum_pct, 2),
                alpha_pct=round(alpha_pct, 2),
                mdd_pct=round(mdd_pct, 2),
                open_positions_count=len(account.positions),
                trades_today=trades_today,
            )

            state.daily_snapshots = [s for s in state.daily_snapshots if s.date != today]
            state.daily_snapshots.append(snapshot)
            state.daily_snapshots.sort(key=lambda s: s.date)

            state.tuning_history = [t for t in state.tuning_history if t.date != today]
            state.tuning_history.append(tuning)
            state.tuning_history.sort(key=lambda t: t.date)

            state.post_mortems = [pm for pm in state.post_mortems if pm.date != today]
            state.post_mortems.append(post_mortem)
            state.post_mortems.sort(key=lambda pm: pm.date)
            state.post_mortems = state.post_mortems[-30:]
            state.next_day_lessons = list(post_mortem.tomorrow_reflections)
            state.symbol_cooldown_penalties = symbol_penalties

            self.save_config(config)
            self.save_state(state)

            report_path = self.reports_dir / f"{today}.md"
            report_md = self._render_daily_report(
                config=config,
                account=account,
                snapshot=snapshot,
                today_logs=today_actions,
                ranked_strategies=ranked_strategies,
                cur_wf=cur_wf,
                top_wf=top_wf,
                tuning=tuning,
                intel=intel,
                flows=flows,
                premarket_plan=premarket_plan_for_today,
                post_mortem=post_mortem,
            )
            _atomic_write_text(report_path, report_md)
            self._upsert_changelog(snapshot, tuning)

            publish_res: dict[str, Any] | None = None
            if publish:
                pub_snap = self._compose_published_snapshot(
                    today=today,
                    session_type="review",
                    config=eval_config,
                    state=state,
                    account=account,
                    intel=intel,
                    frames=frames,
                    flows=flows,
                    ref_prices=ref_prices,
                    today_actions=today_actions,
                    snapshot=snapshot,
                    report_markdown=report_md,
                    post_mortem=post_mortem,
                    evaluations_override=evaluations_eod,
                )
                publish_res = await self.report_store.publish_snapshot(pub_snap)

            return {
                "status": "REVIEWED",
                "date": today,
                "day_number": snapshot.day_number,
                "snapshot": snapshot.model_dump(),
                "tuning": tuning.model_dump(),
                "post_mortem": post_mortem.model_dump(),
                "ranked_strategies": ranked_strategies,
                "global_intel": intel.model_dump(),
                "investor_flows": {k: v.model_dump() for k, v in flows.items()},
                "report_path": str(report_path),
                "publish": publish_res,
            }
        finally:
            if should_close and isinstance(broker, _LIVE_DATA_BROKERS):
                await broker.aclose()

    def _upsert_changelog(self, snapshot: DailySnapshot, tuning: TuningRecord) -> None:
        header = (
            "# 30일 키움 모의투자 전략 변경 이력\n\n"
            "| 날짜 | Day | 전략 | 누적 수익률 | B&H 대비 Alpha | MDD | 결정 | 사유 |\n"
            "| --- | ---: | --- | ---: | ---: | ---: | --- | --- |\n"
        )
        new_row = (
            f"| {snapshot.date} | {snapshot.day_number}/30 | {tuning.new_strategy.value} | "
            f"{snapshot.cumulative_return_pct:+.2f}% | {snapshot.alpha_pct:+.2f}%p | "
            f"-{snapshot.mdd_pct:.2f}% | {tuning.action} | {tuning.reason} |"
        )
        existing_rows: list[str] = []
        if self.changelog_path.exists():
            for line in self.changelog_path.read_text(encoding="utf-8").splitlines():
                if line.startswith("| 20") and not line.startswith(f"| {snapshot.date} |"):
                    existing_rows.append(line)
        existing_rows.append(new_row)
        _atomic_write_text(self.changelog_path, header + "\n".join(existing_rows) + "\n")

    @staticmethod
    def _render_daily_report(
        *,
        config: ExperimentConfig,
        account: AccountSummary,
        snapshot: DailySnapshot,
        today_logs: list[TradeActionLog],
        ranked_strategies: list[dict[str, Any]],
        cur_wf: dict[str, Any],
        top_wf: dict[str, Any],
        tuning: TuningRecord,
        intel: GlobalIntelSnapshot | None = None,
        flows: dict[str, InvestorFlow] | None = None,
        premarket_plan: PreMarketStrategyPlan | None = None,
        post_mortem: DailyPostMortem | None = None,
    ) -> str:
        lines: list[str] = [
            (
                f"# 키움 모의투자 일일 전략·운용 보고서 "
                f"({snapshot.date}, Day {snapshot.day_number}/30)"
            ),
            "",
            "- **안전 모드**: `KIWOOM_ENV=mock` (실거래 차단)",
            f"- **총 평가자산**: {snapshot.total_equity:,.0f}원 (예수금 {snapshot.cash:,.0f}원)",
            (
                f"- **일간 수익률**: {snapshot.daily_return_pct:+.2f}% | "
                f"**누적 수익률**: {snapshot.cumulative_return_pct:+.2f}%"
            ),
            (
                f"- **8종목 단순보유(B&H) 대비**: {snapshot.benchmark_cum_return_pct:+.2f}% "
                f"(초과수익 {snapshot.alpha_pct:+.2f}%p)"
            ),
            (
                f"- **최대 낙폭(MDD)**: -{snapshot.mdd_pct:.2f}% | "
                f"**보유 종목 수**: {snapshot.open_positions_count}개"
            ),
            "",
        ]
        if premarket_plan is not None:
            buys_str = (
                ", ".join(
                    f"{item.name}({item.composite_score:+.2f})"
                    for item in premarket_plan.buy_candidates
                )
                or "없음"
            )
            avoids_str = (
                ", ".join(
                    f"{item.name}({item.composite_score:+.2f})"
                    for item in premarket_plan.avoid_or_sell_list
                )
                or "없음"
            )
            lines.extend(
                [
                    "## [1부 · 장 시작 전] 오늘의 투자 전략 브리핑 요약",
                    (
                        f"- **시장 스탠스**: `{premarket_plan.stance_label}` "
                        f"(`{premarket_plan.market_stance}`)"
                    ),
                    f"- **핵심 전략**: {premarket_plan.headline_summary}",
                    f"- **장전 매수 후보**: {buys_str}",
                    f"- **장전 매수보류·주의**: {avoids_str}",
                    "",
                    "## [2부 · 장 마감 후] 체결 결과 · 검증 · 자율 개선",
                    "",
                ]
            )
        if post_mortem is not None:
            spread_txt = (
                f"{post_mortem.selection_spread_pct:+.2f}%p"
                if post_mortem.selection_spread_pct is not None
                else "N/A"
            )
            exec_txt = (
                f"{post_mortem.executed_buys_avg_return_pct:+.2f}%"
                if post_mortem.executed_buys_avg_return_pct is not None
                else "N/A"
            )
            lines.extend(
                [
                    "## 1. 오늘 전략 사후 평가 (장전 예측 vs 장마감 실제 결과)",
                    f"- **종합 평가**: {post_mortem.verdict_summary}",
                    (
                        f"- **선별 스프레드 (매수후보 vs 보류)**: `{spread_txt}` | "
                        f"**8종목 평균**: `{post_mortem.universe_avg_return_pct:+.2f}%` | "
                        f"**실체결 평균**: `{exec_txt}`"
                    ),
                    "",
                    "| 종목 | 장전분류 | 실행 | 장전 → 종가 | 등락 | 판정 | 원인 분석 |",
                    "| --- | --- | --- | --- | ---: | --- | --- |",
                ]
            )
            for rev in post_mortem.stock_reviews:
                clean_cause = rev.mismatch_cause.replace("|", "/")
                lines.append(
                    f"| {rev.name} ({rev.symbol}) | `{rev.planned_category}` | "
                    f"`{rev.executed_action}` | {rev.planned_price:,.0f}원 → "
                    f"{rev.close_price:,.0f}원 | {rev.intraday_return_pct:+.2f}% | "
                    f"**{rev.verdict_label}** | {clean_cause} |"
                )
            lines.extend(
                [
                    "",
                    "| 4대 요인 | 표본 | 정합도 | 방향 적중률 | 가중치 조정 | 진단 |",
                    "| --- | ---: | ---: | ---: | --- | --- |",
                ]
            )
            for fd in post_mortem.factor_diagnostics:
                lines.append(
                    f"| {fd.label} | {fd.sample_count} | {fd.alignment_score:+.3f} | "
                    f"{fd.directional_hit_rate_pct:.1f}% | "
                    f"{fd.current_weight * 100:.0f}% → {fd.next_weight * 100:.0f}% | "
                    f"{fd.diagnosis} |"
                )
            if post_mortem.root_causes:
                lines.extend(["", "- **예상과 달랐던 핵심 원인**:"])
                for cause in post_mortem.root_causes:
                    lines.append(f"  - {cause}")
            if post_mortem.tomorrow_reflections:
                lines.extend(["- **내일 투자 자동 반영**:"])
                for ref in post_mortem.tomorrow_reflections:
                    lines.append(f"  - {ref}")
            lines.append("")
        if intel is not None:
            lines.extend(
                [
                    "## 0. 글로벌 매크로 · 해외 뉴스 · 외국인/기관 수급",
                    (
                        f"- **매크로 국면**: `{intel.regime}` | "
                        f"종합 점수 `{intel.combined_score:+.2f}` "
                        f"(매크로 `{intel.macro_score:+.2f}` · 뉴스 `{intel.news_score:+.2f}`) | "
                        f"매수 비중 배수 `{intel.buy_size_multiplier:.2f}x` | "
                        f"손절 강화 `{intel.tighten_stops}`"
                    ),
                ]
            )
            if intel.risk_off_reasons:
                lines.append(f"- **경계/차단 사유**: {', '.join(intel.risk_off_reasons)}")
            if intel.macro_indicators:
                macro_str = " | ".join(
                    f"{m.name} {m.price:,.2f} ({m.change_1d_pct:+.2f}%)"
                    for m in intel.macro_indicators
                )
                lines.append(f"- **글로벌 지표**: {macro_str}")
            if intel.headlines:
                lines.append("- **주요 해외 뉴스 헤드라인**:")
                for h in intel.headlines[:5]:
                    lines.append(
                        f"  - [{h.sentiment_score:+.2f}] {h.title} ({h.source})"
                    )
            if flows:
                lines.append("- **키움 외국인·기관 3일 누적 수급 (`ka10059`)**:")
                for sym, fl in flows.items():
                    lines.append(
                        f"  - {KOSPI8_NAME_MAP.get(sym, sym)}({sym}): {fl.summary}"
                    )
            if intel.symbol_news:
                lines.extend(
                    [
                        "",
                        "- **종목별 최신 뉴스 감성 (한국어 + 외신)**:",
                        "  | 종목 | 성향 | 감성 점수 | 주요 헤드라인 |",
                        "  | --- | --- | ---: | --- |",
                    ]
                )
                for sym in config.symbols:
                    sn = intel.symbol_news.get(sym)
                    if sn is None or sn.headline_count == 0:
                        continue
                    headline_clean = sn.top_headline.replace("|", "/")
                    lines.append(
                        f"  | {sn.name} ({sn.symbol}) | `{sn.bias}` | "
                        f"{sn.sentiment_score:+.2f} | {headline_clean} ({sn.top_source}) |"
                    )
            lines.append("")

        lines.append("## 1. 보유 포지션 현황")
        if account.positions:
            lines.extend(
                [
                    "| 종목 | 수량 | 평균단가 | 현재가 | 평가손익 (수익률) |",
                    "| --- | ---: | ---: | ---: | ---: |",
                ]
            )
            for p in account.positions:
                lines.append(
                    f"| {p.name} ({p.symbol}) | {p.quantity}주 | {p.avg_price:,.0f}원 | "
                    f"{p.current_price:,.0f}원 | "
                    f"{p.unrealized_pnl:+,.0f}원 ({p.return_pct:+.2f}%) |"
                )
        else:
            lines.append("- 현재 보유 중인 종목이 없습니다 (전액 예수금).")

        lines.extend(["", "## 2. 당일 매매·방어 로그"])
        if today_logs:
            for log in today_logs:
                lines.append(
                    f"- [{log.symbol_name}({log.symbol})] `{log.action}` "
                    f"qty={log.quantity} @ {log.price:,.0f}원 — {log.detail}"
                )
        else:
            lines.append("- 당일 기록된 매매 실행 로그가 없습니다.")

        lines.extend(
            [
                "",
                f"## 3. 최근 {config.learning_window_days}거래일 기본 학습 참고 "
                "(과거 백테스트 과신 방지)",
                "| 순위 | 전략 | 평균 수익률 | B&H 대비 Alpha | 평균 MDD | 평균 샤프 | 종합 점수 |",
                "| ---: | --- | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        for idx, row in enumerate(ranked_strategies, start=1):
            lines.append(
                f"| {idx} | {row['label']} (`{row['strategy']}`) | {row['avg_return_pct']:+.2f}% | "
                f"{row['avg_excess_pct']:+.2f}%p | -{row['avg_mdd_pct']:.2f}% | "
                f"{row['avg_sharpe']:.2f} | {row['avg_score']:.3f} |"
            )

        lines.extend(
            [
                "",
                f"- **현재 전략 Walk-Forward (`{cur_wf.get('strategy')}`)**: "
                f"IS 샤프 `{cur_wf.get('avg_is_sharpe')}` → "
                f"OOS 샤프 `{cur_wf.get('avg_oos_sharpe')}`, "
                f"위험도 `{cur_wf.get('overfit_risk')}`",
                f"- **1위 후보 Walk-Forward (`{top_wf.get('strategy')}`)**: "
                f"IS 샤프 `{top_wf.get('avg_is_sharpe')}` → "
                f"OOS 샤프 `{top_wf.get('avg_oos_sharpe')}`, "
                f"위험도 `{top_wf.get('overfit_risk')}`",
                "",
                "## 4. 전략/수치 자율 개선 결정",
                (
                    f"- **결정**: `{tuning.action}` "
                    f"(`{tuning.previous_strategy.value}` → `{tuning.new_strategy.value}`)"
                ),
                f"- **판단 근거**: {tuning.reason}",
            ]
        )
        if tuning.changes:
            lines.append("- **파라미터 변경 내역**:")
            for k, diff in tuning.changes.items():
                lines.append(f"  - `{k}`: `{diff['from']}` → `{diff['to']}`")
        else:
            lines.append("- **파라미터 변경 내역**: 변경 없음 (기존 가드 수치 유지)")

        lines.extend(
            [
                "",
                "## 5. 다음 거래일 운용 설정",
                (
                    f"- 활성 전략: `{config.strategy.value}` | "
                    f"학습 윈도우: `최근 {config.learning_window_days}거래일` | "
                    f"뉴스 매수 문턱: `{config.news_buy_threshold:+.2f}` | "
                    f"하락장 필터: `{config.use_regime_filter}` | "
                    f"ATR 손절/트레일링: `{config.stop_loss_atr_mult}x / "
                    f"{config.trailing_stop_atr_mult}x` | "
                    f"변동성 타겟: `{config.target_volatility_pct}%`"
                ),
            ]
        )
        return "\n".join(lines) + "\n"

    def _build_symbol_evaluations(
        self,
        *,
        config: ExperimentConfig,
        intel: GlobalIntelSnapshot,
        frames: dict[str, pd.DataFrame],
        flows: dict[str, InvestorFlow],
        ref_prices: dict[str, float],
        today_actions: list[TradeActionLog],
        score_penalties: dict[str, float] | None = None,
    ) -> list[SymbolEvaluationSummary]:
        action_by_symbol: dict[str, TradeActionLog] = {}
        for log in today_actions:
            action_by_symbol[log.symbol] = log

        news_strat = NewsCatalystStrategy(
            short_window=config.short_window,
            long_window=config.long_window,
            buy_threshold=config.news_buy_threshold,
            sell_threshold=config.news_sell_threshold,
            news_weight=config.news_weight,
            flow_weight=config.flow_weight,
            global_weight=config.global_weight,
            price_weight=config.price_weight,
        )
        evaluations: list[SymbolEvaluationSummary] = []
        for sym in config.symbols:
            df = frames.get(sym)
            flow = flows.get(sym)
            sym_news = intel.symbol_news.get(sym)
            fallback_px = float(df["close"].iloc[-1]) if df is not None and not df.empty else 0.0
            price = ref_prices.get(sym, fallback_px)

            composite_score = 0.0
            signal = 0
            eval_detail = ""
            components: dict[str, float | None] = {
                "news": 0.0,
                "flow": None,
                "global": 0.0,
                "price": 0.0,
            }
            if df is not None and not df.empty:
                penalty = (score_penalties or {}).get(sym, 0.0)
                signal, composite_score, eval_detail, components = (
                    news_strat.compute_live_components(
                        df, intel, sym, flow=flow, score_penalty=penalty
                    )
                )
                if config.strategy != StrategyName.NEWS_CATALYST:
                    bt_req = _to_backtest_request(config, symbol=sym, days=len(df))
                    strat_signals = create_strategy(bt_req).generate_signals(df)
                    signal = int(strat_signals.iloc[-1])
                    composite_score = round(0.5 * float(signal), 2)
                    strat_label = STRATEGY_LABELS.get(config.strategy, config.strategy.value)
                    eval_detail = f"{strat_label} 신호 {signal:+d} ({eval_detail})"

            logged = action_by_symbol.get(sym)
            if logged is not None:
                action_label = logged.action
                detail = logged.detail or eval_detail
            elif signal > 0:
                action_label = "BUY_READY"
                detail = eval_detail
            elif signal < 0:
                action_label = "SELL_WATCH"
                detail = eval_detail
            else:
                action_label = "HOLD"
                detail = eval_detail

            evaluations.append(
                SymbolEvaluationSummary(
                    symbol=sym,
                    name=KOSPI8_NAME_MAP.get(sym, sym),
                    price=round(price, 2),
                    action=action_label,
                    signal=signal,
                    composite_score=composite_score,
                    symbol_news_score=sym_news.sentiment_score if sym_news else 0.0,
                    symbol_news_bias=sym_news.bias if sym_news else "NEUTRAL",
                    top_headline=sym_news.top_headline if sym_news else "",
                    flow_score=flow.flow_score if flow else None,
                    global_score=float(components.get("global") or 0.0),
                    price_score=float(components.get("price") or 0.0),
                    flow_summary=flow.summary if flow else "",
                    detail=detail,
                )
            )
        return evaluations

    def _compose_published_snapshot(
        self,
        *,
        today: str,
        session_type: Literal["premarket", "trade", "review", "publish"],
        config: ExperimentConfig,
        state: ExperimentState,
        account: AccountSummary,
        intel: GlobalIntelSnapshot,
        frames: dict[str, pd.DataFrame],
        flows: dict[str, InvestorFlow],
        ref_prices: dict[str, float],
        today_actions: list[TradeActionLog],
        snapshot: DailySnapshot | None = None,
        report_markdown: str | None = None,
        premarket_plan: PreMarketStrategyPlan | None = None,
        post_mortem: DailyPostMortem | None = None,
        evaluations_override: list[SymbolEvaluationSummary] | None = None,
    ) -> PublishedReportSnapshot:
        if snapshot is not None:
            daily_ret = snapshot.daily_return_pct
            cum_ret = snapshot.cumulative_return_pct
            bm_cum = snapshot.benchmark_cum_return_pct
            alpha = snapshot.alpha_pct
            mdd = snapshot.mdd_pct
        else:
            prior = [s for s in state.daily_snapshots if s.date < today]
            prev_eq = (
                prior[-1].total_equity
                if prior
                else (state.initial_equity or account.total_equity)
            )
            daily_ret = (
                ((account.total_equity - prev_eq) / prev_eq * 100.0) if prev_eq > 0 else 0.0
            )
            base_eq = state.initial_equity or account.total_equity
            cum_ret = (
                ((account.total_equity - base_eq) / base_eq * 100.0) if base_eq > 0 else 0.0
            )
            bm_vals: list[float] = []
            for sym, base_p in state.benchmark_base_prices.items():
                px = ref_prices.get(sym, 0.0)
                if base_p > 0 and px > 0:
                    bm_vals.append((px / base_p - 1.0) * 100.0)
            bm_cum = sum(bm_vals) / len(bm_vals) if bm_vals else 0.0
            alpha = cum_ret - bm_cum
            peak = max(state.peak_equity, account.total_equity)
            mdd = ((peak - account.total_equity) / peak * 100.0) if peak > 0 else 0.0

        invested = round(sum(p.market_value for p in account.positions), 2)
        account_label = (
            "하이브리드 모의계좌 (키움 실시간 시세·수급 + 로컬 체결)"
            if config.execution_mode == "hybrid_local"
            else "키움 모의투자 (KIWOOM_ENV=mock)"
        )
        account_overview = ReportAccountOverview(
            account_label=account_label,
            total_equity=round(account.total_equity, 2),
            cash=round(account.cash, 2),
            invested_value=invested,
            unrealized_pnl=round(account.unrealized_pnl, 2),
            daily_return_pct=round(daily_ret, 2),
            cumulative_return_pct=round(cum_ret, 2),
            benchmark_cum_return_pct=round(bm_cum, 2),
            alpha_pct=round(alpha, 2),
            mdd_pct=round(mdd, 2),
            positions=list(account.positions),
        )
        strategy_summary = ReportStrategySummary(
            strategy=config.strategy.value,
            strategy_label=STRATEGY_LABELS.get(config.strategy, config.strategy.value),
            learning_window_days=config.learning_window_days,
            news_buy_threshold=config.news_buy_threshold,
            news_sell_threshold=config.news_sell_threshold,
            news_weight=config.news_weight,
            flow_weight=config.flow_weight,
            global_weight=config.global_weight,
            price_weight=config.price_weight,
            stop_loss_atr_mult=config.stop_loss_atr_mult,
            trailing_stop_atr_mult=config.trailing_stop_atr_mult,
            target_volatility_pct=config.target_volatility_pct,
            use_regime_filter=config.use_regime_filter,
            use_global_intel=config.use_global_intel,
            use_investor_flow=config.use_investor_flow,
        )
        evaluations = (
            list(evaluations_override)
            if evaluations_override is not None
            else self._build_symbol_evaluations(
                config=config,
                intel=intel,
                frames=frames,
                flows=flows,
                ref_prices=ref_prices,
                today_actions=today_actions,
                score_penalties=state.symbol_cooldown_penalties,
            )
        )
        order_actions = {
            "ORDER_BUY",
            "ORDER_SELL",
            "STOP_LOSS",
            "TRAILING_STOP",
            "INTEL_RISK_EXIT",
            "EOD_FLATTEN",
            "EOD_CUTOFF_SKIP",
            "SKIP_STOPPED_TODAY",
            "INTEL_BLOCKED",
            "REGIME_BLOCKED",
            "CHASE_BLOCKED",
            "BLOCKED",
        }
        recent_orders = [
            log for log in reversed(state.trade_logs) if log.action in order_actions
        ][:30]
        available_dates = sorted(
            {s.date for s in state.daily_snapshots} | {today}, reverse=True
        )
        md_text = report_markdown
        if md_text is None:
            md_path = self.reports_dir / f"{today}.md"
            if md_path.exists():
                md_text = md_path.read_text(encoding="utf-8")
            else:
                md_text = ""

        resolved_plan = premarket_plan
        if resolved_plan is None and state.latest_premarket_plan is not None:
            if state.latest_premarket_plan.date == today:
                resolved_plan = state.latest_premarket_plan

        if session_type == "premarket":
            report_phase: Literal["premarket", "intraday_trade", "postmarket_review"] = (
                "premarket"
            )
        elif session_type == "trade":
            report_phase = "intraday_trade"
        elif (
            session_type == "publish"
            and snapshot is None
            and not today_actions
            and resolved_plan is not None
        ):
            report_phase = "premarket"
        else:
            report_phase = "postmarket_review"

        resolved_pm = post_mortem
        if resolved_pm is None and state.post_mortems:
            today_pm = next(
                (pm for pm in reversed(state.post_mortems) if pm.date == today), None
            )
            resolved_pm = today_pm or state.post_mortems[-1]

        return PublishedReportSnapshot(
            available=True,
            source="local_disk",
            experiment_id=config.experiment_id,
            published_at=datetime.now(tz=UTC).isoformat(),
            report_date=today,
            day_number=self._day_number(config, today),
            total_days=30,
            start_date=config.start_date,
            end_date=config.end_date,
            last_session_type=session_type,
            report_phase=report_phase,
            premarket_plan=resolved_plan,
            latest_post_mortem=resolved_pm,
            post_mortem_history=list(state.post_mortems[-14:]),
            account=account_overview,
            strategy=strategy_summary,
            global_intel=intel,
            symbol_evaluations=evaluations,
            today_actions=list(today_actions),
            recent_orders=recent_orders,
            daily_snapshots=list(state.daily_snapshots),
            tuning_history=list(state.tuning_history),
            available_dates=available_dates,
            report_markdown=md_text,
        )

    @staticmethod
    def _stop_multiplier_for_intel(intel: GlobalIntelSnapshot) -> float:
        if intel.regime == "RISK_OFF":
            return 0.75
        if intel.tighten_stops:
            return 0.85
        return 1.0

    def _build_premarket_plan(
        self,
        *,
        today: str,
        config: ExperimentConfig,
        intel: GlobalIntelSnapshot,
        frames: dict[str, pd.DataFrame],
        flows: dict[str, InvestorFlow],
        ref_prices: dict[str, float],
        evaluations: list[SymbolEvaluationSummary],
        state: ExperimentState | None = None,
    ) -> PreMarketStrategyPlan:
        stop_mult = self._stop_multiplier_for_intel(intel)
        eff_sl_mult = config.stop_loss_atr_mult * stop_mult

        buy_candidates: list[PreMarketStockPlan] = []
        watch_list: list[PreMarketStockPlan] = []
        avoid_or_sell_list: list[PreMarketStockPlan] = []

        for ev in evaluations:
            sym = ev.symbol
            df = frames.get(sym)
            flow = flows.get(sym)
            decision = (
                evaluate_symbol_intel(intel, sym, flow=flow)
                if config.use_global_intel
                else None
            )
            atr_val = ev.price * 0.02
            if df is not None and len(df) >= 5:
                atr_s = compute_atr(df, 14)
                if pd.notna(atr_s.iloc[-1]) and float(atr_s.iloc[-1]) > 0:
                    atr_val = float(atr_s.iloc[-1])
            stop_px = round(max(0.0, ev.price - eff_sl_mult * atr_val), 0)

            is_avoid = (
                (decision is not None and not decision.allow_buy)
                or ev.signal == -1
                or ev.composite_score <= config.news_sell_threshold
                or ev.symbol_news_score <= -0.30
            )
            is_buy = (
                (decision is None or decision.allow_buy)
                and (
                    ev.signal == 1
                    or ev.composite_score >= max(0.15, config.news_buy_threshold - 0.05)
                )
            )

            parts = [f"뉴스 {ev.symbol_news_score:+.2f}"]
            if ev.flow_summary:
                parts.append(ev.flow_summary)
            if decision is not None and not decision.allow_buy:
                parts.append(decision.reason)
            elif ev.detail:
                parts.append(ev.detail)
            rationale = " | ".join(parts)

            if is_avoid:
                stock_plan = PreMarketStockPlan(
                    symbol=sym,
                    name=ev.name,
                    current_price=ev.price,
                    category="AVOID_OR_SELL",
                    composite_score=ev.composite_score,
                    news_score=ev.symbol_news_score,
                    flow_score=ev.flow_score,
                    global_score=ev.global_score,
                    price_score=ev.price_score,
                    atr_stop_price=stop_px,
                    rationale=rationale,
                    top_headline=ev.top_headline,
                )
                avoid_or_sell_list.append(stock_plan)
            elif is_buy:
                stock_plan = PreMarketStockPlan(
                    symbol=sym,
                    name=ev.name,
                    current_price=ev.price,
                    category="BUY_CANDIDATE",
                    composite_score=ev.composite_score,
                    news_score=ev.symbol_news_score,
                    flow_score=ev.flow_score,
                    global_score=ev.global_score,
                    price_score=ev.price_score,
                    atr_stop_price=stop_px,
                    rationale=rationale,
                    top_headline=ev.top_headline,
                )
                buy_candidates.append(stock_plan)
            else:
                stock_plan = PreMarketStockPlan(
                    symbol=sym,
                    name=ev.name,
                    current_price=ev.price,
                    category="WATCH",
                    composite_score=ev.composite_score,
                    news_score=ev.symbol_news_score,
                    flow_score=ev.flow_score,
                    global_score=ev.global_score,
                    price_score=ev.price_score,
                    atr_stop_price=stop_px,
                    rationale=rationale,
                    top_headline=ev.top_headline,
                )
                watch_list.append(stock_plan)

        buy_candidates.sort(key=lambda s: s.composite_score, reverse=True)
        watch_list.sort(key=lambda s: s.composite_score, reverse=True)
        avoid_or_sell_list.sort(key=lambda s: s.composite_score)

        if intel.regime == "RISK_OFF":
            stance: Literal[
                "AGGRESSIVE",
                "SELECTIVE_BUY",
                "CAUTIOUS_WATCH",
                "DEFENSIVE_HOLD",
            ] = "DEFENSIVE_HOLD"
            stance_label = "매수 중단 · 현금 방어 (RISK_OFF)"
        elif intel.regime == "RISK_ON" and len(buy_candidates) >= 2:
            stance = "AGGRESSIVE"
            stance_label = "우호적 매수 확대 (RISK_ON)"
        elif buy_candidates and intel.regime == "CAUTION":
            stance = "SELECTIVE_BUY"
            stance_label = "경계 속 선별 매수"
        elif buy_candidates:
            stance = "SELECTIVE_BUY"
            stance_label = "중립 선별 매수"
        else:
            stance = "CAUTIOUS_WATCH"
            stance_label = "보수적 관망 · 현금 유지"

        macro_map = {m.symbol: m for m in intel.macro_indicators}
        sox_txt = (
            f"SOX {macro_map['^SOX'].change_1d_pct:+.2f}%"
            if "^SOX" in macro_map
            else "SOX 데이터 대기"
        )
        vix_txt = (
            f"VIX {macro_map['^VIX'].price:.1f}"
            if "^VIX" in macro_map
            else "VIX 데이터 대기"
        )
        buy_names = ", ".join(b.name for b in buy_candidates[:3]) or "없음"
        avoid_names = ", ".join(a.name for a in avoid_or_sell_list[:3]) or "없음"
        headline_summary = (
            f"글로벌 매크로 {intel.regime} ({sox_txt}, {vix_txt}) 국면에서 "
            f"매수 후보 {len(buy_candidates)}종목({buy_names}) 선별 · "
            f"매수 보류/주의 {len(avoid_or_sell_list)}종목({avoid_names})."
        )

        key_drivers: list[str] = []
        if intel.macro_indicators:
            key_drivers.append(
                " | ".join(
                    f"{m.name} {m.price:,.2f} ({m.change_1d_pct:+.2f}%)"
                    for m in intel.macro_indicators
                )
            )
        if intel.risk_off_reasons:
            key_drivers.append(f"경계 요인: {', '.join(intel.risk_off_reasons)}")
        for h in intel.headlines[:2]:
            key_drivers.append(f"[{h.sentiment_score:+.2f}] {h.title} ({h.source})")

        eff_ts = round(config.trailing_stop_atr_mult * stop_mult, 2)
        eff_macro_mult = (
            max(intel.buy_size_multiplier, config.caution_size_multiplier)
            if intel.regime == "CAUTION"
            else intel.buy_size_multiplier
        )
        execution_rules = [
            (
                f"전략 가중치: 종목뉴스 {round(config.news_weight * 100)}% + "
                f"수급 {round(config.flow_weight * 100)}% + "
                f"매크로 {round(config.global_weight * 100)}% + "
                f"단기20일 {round(config.price_weight * 100)}%"
            ),
            (
                f"매수 기준: 종합점수 >= {config.news_buy_threshold:+.2f} "
                f"(매크로 비중 배수 {eff_macro_mult:.2f}x, "
                f"종목당 최대 {config.per_symbol_max_weight_pct:.0f}%)"
            ),
            (
                f"리스크 방어: ATR 손절 {round(eff_sl_mult, 2)}x / "
                f"트레일링 {eff_ts}x (외국인·기관 동반 순매도·대형 악재 뉴스 시 매수 차단)"
            ),
            (
                "실행 안전장치: 하이브리드 모의체결 (키움 실시간 시세·수급 + 로컬 원장) "
                "· KIWOOM_ENV=mock · LIVE_TRADING_ENABLED=false"
                if config.execution_mode == "hybrid_local"
                else "실행 안전장치: KIWOOM_ENV=mock · LIVE_TRADING_ENABLED=false"
            ),
        ]

        carried_lessons = list(state.next_day_lessons) if state is not None else []
        prev_grade = ""
        if state is not None:
            prior_pms = [pm for pm in state.post_mortems if pm.date < today]
            if prior_pms:
                last_pm = prior_pms[-1]
                prev_grade = (
                    f"{last_pm.date} 등급 {last_pm.overall_grade} "
                    f"(적중률 {last_pm.hit_rate_pct:.1f}%)"
                )

        return PreMarketStrategyPlan(
            date=today,
            generated_at=datetime.now(tz=UTC).isoformat(),
            market_stance=stance,
            stance_label=stance_label,
            headline_summary=headline_summary,
            key_macro_drivers=key_drivers,
            buy_candidates=buy_candidates,
            watch_list=watch_list,
            avoid_or_sell_list=avoid_or_sell_list,
            execution_rules=execution_rules,
            carried_over_lessons=carried_lessons,
            previous_review_grade=prev_grade,
        )

    @staticmethod
    def _render_premarket_markdown(
        *,
        config: ExperimentConfig,
        account: AccountSummary,
        day_number: int,
        intel: GlobalIntelSnapshot,
        plan: PreMarketStrategyPlan,
        evaluations: list[SymbolEvaluationSummary],
    ) -> str:
        lines: list[str] = [
            f"# 키움 모의투자 일일 전략·운용 보고서 ({plan.date}, Day {day_number}/30)",
            "",
            "- **작성 시점**: `[1부 · 장 시작 전 전략 브리핑]` (09:20 자동매매 대기)",
            "- **안전 모드**: `KIWOOM_ENV=mock` (실거래 차단)",
            (
                f"- **현재 모의계좌**: 총 평가자산 {account.total_equity:,.0f}원 "
                f"(주문 가능 예수금 {account.cash:,.0f}원 · 보유 {len(account.positions)}종목)"
            ),
            f"- **시장 스탠스**: `{plan.stance_label}` (`{plan.market_stance}`)",
            f"- **오늘의 핵심 전략**: {plan.headline_summary}",
            "",
            "## [1부 · 장 시작 전] 밤사이 매크로 · 해외·한국 뉴스 분석",
            (
                f"- **매크로 국면**: `{intel.regime}` | 종합 `{intel.combined_score:+.2f}` | "
                f"매수 비중 배수 `{intel.buy_size_multiplier:.2f}x` | "
                f"손절 강화 `{intel.tighten_stops}`"
            ),
        ]
        for driver in plan.key_macro_drivers:
            lines.append(f"- {driver}")

        lines.extend(
            [
                "",
                "## [1부 · 장 시작 전] 오늘의 종목별 대응 전략",
                "| 구분 | 종목 | 현재가 | 뉴스 | 수급 | 종합 | 예상 ATR 손절 | 핵심 근거 |",
                "| --- | --- | ---: | ---: | ---: | ---: | ---: | --- |",
            ]
        )
        ordered = plan.buy_candidates + plan.watch_list + plan.avoid_or_sell_list
        cat_kr = {
            "BUY_CANDIDATE": "매수 후보",
            "WATCH": "중립 관망",
            "AVOID_OR_SELL": "주의/보류",
        }
        for item in ordered:
            flow_txt = f"{item.flow_score:+.2f}" if item.flow_score is not None else "N/A"
            clean_rat = item.rationale.replace("|", "/")
            lines.append(
                f"| {cat_kr[item.category]} | {item.name} ({item.symbol}) | "
                f"{item.current_price:,.0f}원 | {item.news_score:+.2f} | "
                f"{flow_txt} | {item.composite_score:+.2f} | "
                f"{item.atr_stop_price:,.0f}원 | {clean_rat} |"
            )

        lines.extend(["", "## [1부 · 장 시작 전] 09:20 자동매매 실행 가드레일"])
        for rule in plan.execution_rules:
            lines.append(f"- {rule}")
        if plan.carried_over_lessons:
            lines.extend(["", "## [1부 · 장 시작 전] 전일 복기 교훈 및 반영 사항"])
            if plan.previous_review_grade:
                lines.append(f"- **전일 평가 결과**: {plan.previous_review_grade}")
            for lesson in plan.carried_over_lessons:
                lines.append(f"- {lesson}")
        if account.positions:
            lines.extend(["", "## 현재 보유 포지션 점검"])
            for pos in account.positions:
                lines.append(
                    f"- {pos.name}({pos.symbol}): {pos.quantity}주 @ {pos.avg_price:,.0f}원 "
                    f"(현재 {pos.current_price:,.0f}원, {pos.return_pct:+.2f}%)"
                )
        if not ordered and evaluations:
            lines.append("- 평가 가능한 종목 데이터가 없습니다.")
        return "\n".join(lines) + "\n"

    async def run_premarket_briefing(
        self,
        *,
        now_kst: datetime | None = None,
        shared_intel: GlobalIntelSnapshot | None = None,
        publish: bool = True,
    ) -> dict[str, Any]:
        """Generate morning pre-market strategy MD (1st daily update) & publish to Blob."""
        assert_mock_only(self.settings)
        now = (now_kst or datetime.now(tz=KST)).astimezone(KST)
        today = now.date().isoformat()
        config = self.load_or_init_config(now)
        state = self.load_state()
        broker, should_close = self._create_broker(config)

        try:
            if shared_intel is not None:
                intel = shared_intel
            elif config.use_global_intel:
                intel = await self.intel_service.get_snapshot(force_refresh=True)
            else:
                intel = GlobalIntelSnapshot(fetched_at=datetime.now(tz=UTC).isoformat())
            account = await broker.get_account_summary()
            if state.initial_equity <= 0 and account.total_equity > 0:
                state.initial_equity = account.total_equity
            if account.total_equity > state.peak_equity:
                state.peak_equity = account.total_equity

            frames: dict[str, pd.DataFrame] = {}
            flows: dict[str, InvestorFlow] = {}
            ref_prices: dict[str, float] = {}
            for sym in config.symbols:
                try:
                    candles = await broker.get_daily_candles(sym, days=240)
                except BrokerError:
                    continue
                if not candles:
                    continue
                frames[sym] = pd.DataFrame([c.model_dump() for c in candles])
                state.benchmark_base_prices.setdefault(sym, float(candles[-1].close))
                ref_prices[sym] = await self._resolve_ref_price(
                    broker, sym, float(candles[-1].close)
                )
                if (
                    config.use_global_intel
                    and config.use_investor_flow
                    and isinstance(broker, _LIVE_DATA_BROKERS)
                ):
                    flow = await broker.get_investor_flow(sym)
                    if flow is not None:
                        flows[sym] = flow

            today_actions = [log for log in state.trade_logs if log.date == today]
            evaluations = self._build_symbol_evaluations(
                config=config,
                intel=intel,
                frames=frames,
                flows=flows,
                ref_prices=ref_prices,
                today_actions=today_actions,
                score_penalties=state.symbol_cooldown_penalties,
            )
            plan = self._build_premarket_plan(
                today=today,
                config=config,
                intel=intel,
                frames=frames,
                flows=flows,
                ref_prices=ref_prices,
                evaluations=evaluations,
                state=state,
            )
            state.latest_premarket_plan = plan
            self.save_state(state)

            day_num = self._day_number(config, today)
            premarket_md = self._render_premarket_markdown(
                config=config,
                account=account,
                day_number=day_num,
                intel=intel,
                plan=plan,
                evaluations=evaluations,
            )
            premarket_path = self.reports_dir / f"{today}-premarket.md"
            daily_path = self.reports_dir / f"{today}.md"
            _atomic_write_text(premarket_path, premarket_md)
            _atomic_write_text(daily_path, premarket_md)

            publish_res: dict[str, Any] | None = None
            if publish:
                pub_snap = self._compose_published_snapshot(
                    today=today,
                    session_type="premarket",
                    config=config,
                    state=state,
                    account=account,
                    intel=intel,
                    frames=frames,
                    flows=flows,
                    ref_prices=ref_prices,
                    today_actions=today_actions,
                    report_markdown=premarket_md,
                    premarket_plan=plan,
                )
                publish_res = await self.report_store.publish_snapshot(pub_snap)
            return {
                "status": "PREMARKET_BRIEFED",
                "date": today,
                "day_number": day_num,
                "premarket_plan": plan.model_dump(),
                "report_path": str(daily_path),
                "premarket_report_path": str(premarket_path),
                "publish": publish_res,
            }
        finally:
            if should_close and isinstance(broker, _LIVE_DATA_BROKERS):
                await broker.aclose()

    async def publish_latest_snapshot(
        self, *, now_kst: datetime | None = None
    ) -> dict[str, Any]:
        """Collect current live mock state/intel and publish report snapshot."""
        assert_mock_only(self.settings)
        now = (now_kst or datetime.now(tz=KST)).astimezone(KST)
        today = now.date().isoformat()
        config = self.load_or_init_config(now)
        state = self.load_state()
        broker, should_close = self._create_broker(config)

        try:
            intel = (
                await self.intel_service.get_snapshot()
                if config.use_global_intel
                else GlobalIntelSnapshot(fetched_at=datetime.now(tz=UTC).isoformat())
            )
            account = await broker.get_account_summary()
            frames: dict[str, pd.DataFrame] = {}
            flows: dict[str, InvestorFlow] = {}
            ref_prices: dict[str, float] = {}
            for sym in config.symbols:
                try:
                    candles = await broker.get_daily_candles(sym, days=240)
                except BrokerError:
                    continue
                if not candles:
                    continue
                frames[sym] = pd.DataFrame([c.model_dump() for c in candles])
                ref_prices[sym] = await self._resolve_ref_price(
                    broker, sym, float(candles[-1].close)
                )
                if (
                    config.use_global_intel
                    and config.use_investor_flow
                    and isinstance(broker, _LIVE_DATA_BROKERS)
                ):
                    flow = await broker.get_investor_flow(sym)
                    if flow is not None:
                        flows[sym] = flow

            today_actions = [log for log in state.trade_logs if log.date == today]
            snap = next(
                (s for s in reversed(state.daily_snapshots) if s.date == today), None
            )
            pub_snap = self._compose_published_snapshot(
                today=today,
                session_type="publish",
                config=config,
                state=state,
                account=account,
                intel=intel,
                frames=frames,
                flows=flows,
                ref_prices=ref_prices,
                today_actions=today_actions,
                snapshot=snap,
            )
            publish_res = await self.report_store.publish_snapshot(pub_snap)
            return {
                "status": "PUBLISHED",
                "date": today,
                "publish": publish_res,
            }
        finally:
            if should_close and isinstance(broker, _LIVE_DATA_BROKERS):
                await broker.aclose()

    async def get_market_intel_snapshot(self) -> dict[str, Any]:
        """Fetch global macro, foreign headlines, and optional 8-stock Kiwoom flows."""
        intel = await self.intel_service.get_snapshot(force_refresh=True)
        config = self.load_or_init_config()
        flows: dict[str, Any] = {}
        broker, should_close = self._create_broker(config)
        try:
            if isinstance(broker, _LIVE_DATA_BROKERS):
                for sym in config.symbols:
                    flow = await broker.get_investor_flow(sym)
                    if flow is not None:
                        flows[sym] = flow.model_dump()
        finally:
            if should_close and isinstance(broker, _LIVE_DATA_BROKERS):
                await broker.aclose()

        return {
            "intel": intel.model_dump(),
            "investor_flows": flows,
        }

    def get_status(self) -> dict[str, Any]:
        """Return read-only experiment status without mutating disk."""
        if (self.base_dir / "arena.json").exists():
            from app.experiment.arena import ArenaExperimentManager

            return ArenaExperimentManager(
                settings=self.settings,
                base_dir=self.base_dir,
                intel_service=self.intel_service,
                report_store=self.report_store,
            ).get_status()
        if not self.config_path.exists():
            return {
                "initialized": False,
                "experiment_id": "mock-30d",
                "mock_only": self.settings.kiwoom_env == "mock"
                and not self.settings.live_trading_enabled,
            }
        config = ExperimentConfig.model_validate_json(
            self.config_path.read_text(encoding="utf-8")
        )
        state = self.load_state()
        latest_snapshot = state.daily_snapshots[-1] if state.daily_snapshots else None
        latest_tuning = state.tuning_history[-1] if state.tuning_history else None
        latest_report = (
            str(self.reports_dir / f"{latest_snapshot.date}.md")
            if latest_snapshot is not None
            else None
        )
        return {
            "initialized": True,
            "experiment_id": config.experiment_id,
            "mock_only": self.settings.kiwoom_env == "mock"
            and not self.settings.live_trading_enabled,
            "start_date": config.start_date,
            "end_date": config.end_date,
            "days_recorded": len(state.daily_snapshots),
            "total_days": 30,
            "config": config.model_dump(),
            "latest_snapshot": latest_snapshot.model_dump() if latest_snapshot else None,
            "latest_tuning": latest_tuning.model_dump() if latest_tuning else None,
            "latest_report_path": latest_report,
        }
