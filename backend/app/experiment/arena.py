"""Multi-arm 5-strategy arena orchestrator sharing 1x live market data across arms."""

from __future__ import annotations

import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo

import pandas as pd

from app.backtest.engine import STRATEGY_LABELS
from app.broker.base import BrokerClient
from app.broker.hybrid_mock import HybridMockBroker, HybridMockLedger
from app.broker.kiwoom_rest import KiwoomRestClient
from app.broker.paper_broker import PaperBroker
from app.config import Settings
from app.experiment.manager import (
    DEFAULT_EXPERIMENT_DIR,
    MockExperimentManager,
    _atomic_write_text,
    assert_mock_only,
    is_krx_regular_hours,
)
from app.experiment.models import (
    KOSPI8_NAME_MAP,
    ArenaArmDefinition,
    ArenaArmReport,
    ArenaConfig,
    ArenaReportSummary,
    ArenaState,
    DailyPostMortem,
    DailySnapshot,
    ExperimentConfig,
    ExperimentState,
    PreMarketStrategyPlan,
    PublishedReportSnapshot,
    ReportAccountOverview,
    ReportStrategySummary,
    TradeActionLog,
)
from app.experiment.report_store import ReportBlobStore
from app.market_intel.models import GlobalIntelSnapshot, InvestorFlow
from app.market_intel.service import GlobalMarketIntelService
from app.models.schemas import (
    AccountSummary,
    Candle,
    OrderRecord,
    OrderRequest,
    Position,
    QuoteTick,
    StrategyName,
    SymbolInfo,
)

KST = ZoneInfo("Asia/Seoul")
_MISSING = object()


class SharedMarketDataClient(BrokerClient):
    """Session-scoped read-only market data proxy so 5 arms make only 1x API calls."""

    def __init__(self, market_data: BrokerClient) -> None:
        self._market_data = market_data
        self._candle_cache: dict[tuple[str, int], list[Candle]] = {}
        self._price_cache: dict[str, float] = {}
        self._flow_cache: dict[str, Any] = {}

    async def get_daily_candles(self, symbol: str, days: int = 90) -> list[Candle]:
        key = (symbol, days)
        if key not in self._candle_cache:
            self._candle_cache[key] = await self._market_data.get_daily_candles(
                symbol, days=days
            )
        return list(self._candle_cache[key])

    async def get_reference_price(self, symbol: str) -> float:
        if symbol not in self._price_cache:
            ref_getter = getattr(self._market_data, "get_reference_price", None)
            if callable(ref_getter):
                self._price_cache[symbol] = float(await ref_getter(symbol))
            else:
                self._price_cache[symbol] = float(self._market_data.get_quote(symbol).price)
        return self._price_cache[symbol]

    async def get_investor_flow(self, symbol: str) -> InvestorFlow | None:
        if symbol not in self._flow_cache:
            flow_getter = getattr(self._market_data, "get_investor_flow", None)
            if callable(flow_getter):
                flow = await flow_getter(symbol)
            else:
                flow = None
            self._flow_cache[symbol] = _MISSING if flow is None else flow
        cached = self._flow_cache[symbol]
        return None if cached is _MISSING else cached

    def list_symbols(self) -> list[SymbolInfo]:
        return self._market_data.list_symbols()

    def get_quote(self, symbol: str) -> QuoteTick:
        return self._market_data.get_quote(symbol)

    async def aclose(self) -> None:
        closer = getattr(self._market_data, "aclose", None)
        if callable(closer):
            await closer()

    async def get_account_summary(self) -> AccountSummary:
        raise NotImplementedError("Orders and accounts are managed per-arm by HybridMockBroker.")

    async def place_order(self, order: OrderRequest) -> OrderRecord:
        raise NotImplementedError("Orders and accounts are managed per-arm by HybridMockBroker.")

    async def cancel_order(
        self, order_id: str, symbol: str = "", quantity: int = 0
    ) -> OrderRecord:
        raise NotImplementedError("Orders and accounts are managed per-arm by HybridMockBroker.")

    async def list_orders(self) -> list[OrderRecord]:
        raise NotImplementedError("Orders and accounts are managed per-arm by HybridMockBroker.")


def build_default_5arm_preset(
    *,
    total_capital: float = 500_000_000.0,
    start_date: str,
    end_date: str,
    arena_id: str = "mock-30d",
    execution_mode: Literal["kiwoom_mock", "hybrid_local"] = "hybrid_local",
) -> tuple[ArenaConfig, dict[str, ExperimentConfig]]:
    """Build the 500M KRW orthogonal 5-arm arena preset (100M KRW per strategy arm)."""
    per_arm = round(total_capital / 5.0, 2)
    std_max_order = round(per_arm * 0.35, 2)

    arms = [
        ArenaArmDefinition(
            arm_id="adaptive_news",
            label="균형 자율학습",
            description=(
                "뉴스·1일/3일 수급·매크로·추세 4팩터 균형 + 5거래일 롤링 주간 통계 보정"
            ),
            initial_capital=per_arm,
            is_primary=True,
        ),
        ArenaArmDefinition(
            arm_id="mean_reversion",
            label="과매도 역추세",
            description=(
                "RSI(7) 과매도(35) 반등 매수 · 과매수(68) 익절 · "
                "글로벌 RISK_OFF/개별악재만 차단하는 역추세 전략"
            ),
            initial_capital=per_arm,
        ),
        ArenaArmDefinition(
            arm_id="intraday_flat",
            label="당일청산 (무이월)",
            description=(
                "균형 자율학습과 동일 기준 진입(13:30 마감) 후 15:05 KST 전량 청산 A/B 대조군"
            ),
            initial_capital=per_arm,
        ),
        ArenaArmDefinition(
            arm_id="volatility_breakout",
            label="변동성 돌파",
            description=(
                "래리 윌리엄스 변동성 돌파(k=0.5) · 매크로필터 OFF 순수 단기 모멘텀 대조군"
            ),
            initial_capital=per_arm,
        ),
        ArenaArmDefinition(
            arm_id="dual_momentum",
            label="듀얼 모멘텀",
            description=(
                "60거래일 절대 모멘텀 + 추세 필터 · 매크로필터 OFF 순수 중기 추세 대조군"
            ),
            initial_capital=per_arm,
        ),
    ]

    configs: dict[str, ExperimentConfig] = {
        "adaptive_news": ExperimentConfig(
            experiment_id=f"{arena_id}-adaptive_news",
            start_date=start_date,
            end_date=end_date,
            strategy=StrategyName.NEWS_CATALYST,
            news_weight=0.35,
            flow_weight=0.25,
            global_weight=0.20,
            price_weight=0.20,
            news_buy_threshold=0.18,
            news_sell_threshold=-0.18,
            stop_loss_atr_mult=2.0,
            trailing_stop_atr_mult=2.5,
            target_volatility_pct=45.0,
            per_symbol_max_weight_pct=25.0,
            max_single_order_krw=std_max_order,
            caution_size_multiplier=0.75,
            allow_scale_in=True,
            max_intraday_chase_pct=1.5,
            calibration_interval_days=5,
            calibration_window_days=5,
            auto_tune=True,
            execution_mode=execution_mode,
            local_initial_cash=per_arm,
            eod_flatten=False,
        ),
        "mean_reversion": ExperimentConfig(
            experiment_id=f"{arena_id}-mean_reversion",
            start_date=start_date,
            end_date=end_date,
            strategy=StrategyName.RSI_MEAN_REVERSION,
            rsi_period=7,
            rsi_oversold=35.0,
            rsi_overbought=68.0,
            use_regime_filter=False,
            use_global_intel=True,
            use_investor_flow=False,
            stop_loss_atr_mult=1.8,
            trailing_stop_atr_mult=2.2,
            target_volatility_pct=40.0,
            per_symbol_max_weight_pct=25.0,
            max_single_order_krw=std_max_order,
            caution_size_multiplier=0.70,
            allow_scale_in=False,
            auto_tune=False,
            execution_mode=execution_mode,
            local_initial_cash=per_arm,
            eod_flatten=False,
        ),
        "intraday_flat": ExperimentConfig(
            experiment_id=f"{arena_id}-intraday_flat",
            start_date=start_date,
            end_date=end_date,
            strategy=StrategyName.NEWS_CATALYST,
            news_weight=0.35,
            flow_weight=0.25,
            global_weight=0.20,
            price_weight=0.20,
            news_buy_threshold=0.18,
            news_sell_threshold=-0.18,
            stop_loss_atr_mult=1.6,
            trailing_stop_atr_mult=2.0,
            target_volatility_pct=45.0,
            per_symbol_max_weight_pct=25.0,
            max_single_order_krw=std_max_order,
            caution_size_multiplier=0.75,
            allow_scale_in=False,
            max_intraday_chase_pct=1.5,
            auto_tune=False,
            execution_mode=execution_mode,
            local_initial_cash=per_arm,
            eod_flatten=True,
            eod_entry_cutoff_hhmm="13:30",
            eod_flatten_hhmm="15:05",
        ),
        "volatility_breakout": ExperimentConfig(
            experiment_id=f"{arena_id}-volatility_breakout",
            start_date=start_date,
            end_date=end_date,
            strategy=StrategyName.VOLATILITY_BREAKOUT,
            breakout_k=0.5,
            use_noise_filter=True,
            short_window=5,
            long_window=20,
            trend_ma_window=20,
            use_regime_filter=True,
            use_global_intel=False,
            use_investor_flow=False,
            stop_loss_atr_mult=2.0,
            trailing_stop_atr_mult=2.5,
            target_volatility_pct=40.0,
            per_symbol_max_weight_pct=25.0,
            max_single_order_krw=std_max_order,
            caution_size_multiplier=0.60,
            allow_scale_in=False,
            auto_tune=False,
            execution_mode=execution_mode,
            local_initial_cash=per_arm,
            eod_flatten=False,
        ),
        "dual_momentum": ExperimentConfig(
            experiment_id=f"{arena_id}-dual_momentum",
            start_date=start_date,
            end_date=end_date,
            strategy=StrategyName.DUAL_MOMENTUM,
            momentum_window=60,
            trend_ma_window=60,
            short_window=5,
            long_window=20,
            use_regime_filter=True,
            use_global_intel=False,
            use_investor_flow=False,
            stop_loss_atr_mult=2.2,
            trailing_stop_atr_mult=3.0,
            target_volatility_pct=40.0,
            per_symbol_max_weight_pct=25.0,
            max_single_order_krw=std_max_order,
            caution_size_multiplier=0.60,
            allow_scale_in=False,
            auto_tune=False,
            execution_mode=execution_mode,
            local_initial_cash=per_arm,
            eod_flatten=False,
        ),
    }

    arena_cfg = ArenaConfig(
        arena_id=arena_id,
        start_date=start_date,
        end_date=end_date,
        total_seed_capital=total_capital,
        execution_mode=execution_mode,
        arms=arms,
    )
    return arena_cfg, configs


def _summarize_arm_params(cfg: ExperimentConfig) -> str:
    if cfg.strategy == StrategyName.NEWS_CATALYST:
        cutoff_txt = f" · {cfg.eod_entry_cutoff_hhmm} 진입마감" if cfg.eod_entry_cutoff_hhmm else ""
        flat_txt = f"{cutoff_txt} · {cfg.eod_flatten_hhmm} 청산" if cfg.eod_flatten else ""
        tune_txt = f" · {cfg.calibration_interval_days}일 롤링보정" if cfg.auto_tune else ""
        return (
            f"뉴스 {round(cfg.news_weight * 100)} / 수급 {round(cfg.flow_weight * 100)} / "
            f"매크로 {round(cfg.global_weight * 100)} / 추세 {round(cfg.price_weight * 100)}% | "
            f"문턱 +{cfg.news_buy_threshold:.2f} · "
            f"ATR {cfg.stop_loss_atr_mult}x{flat_txt}{tune_txt}"
        )
    if cfg.strategy == StrategyName.RSI_MEAN_REVERSION:
        intel_note = " · RISK_OFF/악재필터 ON" if cfg.use_global_intel else " · 매크로필터 OFF"
        return (
            f"RSI({cfg.rsi_period}) 과매도 {cfg.rsi_oversold:.0f} / "
            f"과매수 {cfg.rsi_overbought:.0f} · ATR {cfg.stop_loss_atr_mult}x{intel_note}"
        )
    intel_txt = "" if cfg.use_global_intel else " · 매크로필터 OFF"
    if cfg.strategy == StrategyName.VOLATILITY_BREAKOUT:
        return (
            f"돌파 k={cfg.breakout_k:.1f} · 노이즈필터 {'ON' if cfg.use_noise_filter else 'OFF'} | "
            f"SMA {cfg.short_window}/{cfg.long_window} · ATR {cfg.stop_loss_atr_mult}x{intel_txt}"
        )
    return (
        f"모멘텀 {cfg.momentum_window}일 · 추세SMA {cfg.trend_ma_window}일 | "
        f"EMA {cfg.short_window}/{cfg.long_window} · ATR {cfg.stop_loss_atr_mult}x{intel_txt}"
    )


class ArenaExperimentManager:
    """Coordinates 5 parallel strategy arms sharing 1x market data and 1x cloud publish."""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        base_dir: Path | None = None,
        market_data_client: BrokerClient | None = None,
        intel_service: GlobalMarketIntelService | None = None,
        report_store: ReportBlobStore | None = None,
    ) -> None:
        self.settings = settings or Settings()
        self.base_dir = base_dir or DEFAULT_EXPERIMENT_DIR
        self._market_data_client = market_data_client
        self.intel_service = intel_service or GlobalMarketIntelService()
        self.report_store = report_store or ReportBlobStore(
            self.settings, local_dir=self.base_dir
        )

    @classmethod
    def is_arena_enabled(cls, base_dir: Path | None = None) -> bool:
        return ((base_dir or DEFAULT_EXPERIMENT_DIR) / "arena.json").exists()

    @property
    def arena_config_path(self) -> Path:
        return self.base_dir / "arena.json"

    @property
    def arena_state_path(self) -> Path:
        return self.base_dir / "arena_state.json"

    @property
    def arms_dir(self) -> Path:
        return self.base_dir / "arms"

    @property
    def reports_dir(self) -> Path:
        return self.base_dir / "reports"

    @property
    def changelog_path(self) -> Path:
        return self.base_dir / "CHANGELOG.md"

    def arm_dir(self, arm_id: str) -> Path:
        return self.arms_dir / arm_id

    def load_arena_config(self) -> ArenaConfig:
        return ArenaConfig.model_validate_json(
            self.arena_config_path.read_text(encoding="utf-8")
        )

    def save_arena_config(self, cfg: ArenaConfig) -> None:
        _atomic_write_text(self.arena_config_path, cfg.model_dump_json(indent=2))

    def load_arena_state(self) -> ArenaState:
        if self.arena_state_path.exists():
            return ArenaState.model_validate_json(
                self.arena_state_path.read_text(encoding="utf-8")
            )
        return ArenaState()

    def save_arena_state(self, state: ArenaState) -> None:
        _atomic_write_text(self.arena_state_path, state.model_dump_json(indent=2))

    @staticmethod
    def _day_number(arena_cfg: ArenaConfig, today_iso: str) -> int:
        return MockExperimentManager._day_number(
            ExperimentConfig(start_date=arena_cfg.start_date, end_date=arena_cfg.end_date),
            today_iso,
        )

    @staticmethod
    def _resolve_target_arms(
        arena_cfg: ArenaConfig, arm_id: str | None
    ) -> list[ArenaArmDefinition]:
        if arm_id is None:
            return list(arena_cfg.arms)
        matched = [arm for arm in arena_cfg.arms if arm.arm_id == arm_id]
        if not matched:
            valid = ", ".join(a.arm_id for a in arena_cfg.arms)
            raise ValueError(f"Unknown arm_id '{arm_id}'. Valid arms: {valid}")
        return matched

    @staticmethod
    def _primary_arm(arena_cfg: ArenaConfig) -> ArenaArmDefinition:
        for arm in arena_cfg.arms:
            if arm.is_primary:
                return arm
        return arena_cfg.arms[0]

    def _open_shared_market_data(self) -> tuple[SharedMarketDataClient, bool]:
        if self._market_data_client is not None:
            return SharedMarketDataClient(self._market_data_client), False
        if self.settings.broker_mode == "kiwoom":
            return SharedMarketDataClient(KiwoomRestClient(settings=self.settings)), True
        return (
            SharedMarketDataClient(
                PaperBroker(
                    initial_cash=self.settings.initial_paper_cash,
                    enable_live_quotes=True,
                )
            ),
            True,
        )

    def _arm_manager(
        self,
        arm_def: ArenaArmDefinition,
        *,
        shared_market_data: SharedMarketDataClient | None = None,
        intel_service: GlobalMarketIntelService | None = None,
    ) -> MockExperimentManager:
        arm_path = self.arm_dir(arm_def.arm_id)
        broker: BrokerClient | None = None
        if shared_market_data is not None:
            broker = HybridMockBroker(
                shared_market_data,
                arm_path / "paper_ledger.json",
                initial_cash=arm_def.initial_capital,
                account_no=f"HYB-ARENA-{arm_def.arm_id.upper()}",
            )
        return MockExperimentManager(
            settings=self.settings,
            base_dir=arm_path,
            broker=broker,
            intel_service=intel_service or self.intel_service,
            report_store=ReportBlobStore(self.settings, local_dir=arm_path, cloud_enabled=False),
        )

    def init_arena(
        self,
        total_capital: float = 500_000_000.0,
        *,
        reset: bool = False,
        now_kst: datetime | None = None,
        execution_mode: Literal["kiwoom_mock", "hybrid_local"] = "hybrid_local",
    ) -> dict[str, Any]:
        """Initialize the 500M KRW 5-arm arena, safely backing up any prior state."""
        assert_mock_only(self.settings)
        if total_capital <= 0:
            raise ValueError("total_capital must be positive.")
        if self.arena_config_path.exists() and not reset:
            raise ValueError(
                "Arena is already initialized. Pass --reset to re-initialize cleanly."
            )

        now = (now_kst or datetime.now(tz=KST)).astimezone(KST)
        start = now.date()
        end = start + timedelta(days=30)

        legacy_files = [
            "config.json",
            "state.json",
            "paper_ledger.json",
            "CHANGELOG.md",
            "public_report.json",
            "arena.json",
            "arena_state.json",
        ]
        has_legacy = any((self.base_dir / name).exists() for name in legacy_files) or (
            reset and self.arms_dir.exists()
        )
        backup_dir_str: str | None = None
        if has_legacy:
            backup_dir = self.base_dir / "backups" / f"backup-{now.strftime('%Y%m%d-%H%M%S')}"
            backup_dir.mkdir(parents=True, exist_ok=True)
            for name in legacy_files:
                src = self.base_dir / name
                if src.exists():
                    shutil.copy2(src, backup_dir / name)
            for unlink_name in ("config.json", "state.json", "paper_ledger.json"):
                target = self.base_dir / unlink_name
                if target.exists():
                    target.unlink()
            if reset and self.arms_dir.exists():
                shutil.move(str(self.arms_dir), str(backup_dir / "arms"))
            backup_dir_str = str(backup_dir)

        arena_cfg, arm_configs = build_default_5arm_preset(
            total_capital=total_capital,
            start_date=start.isoformat(),
            end_date=end.isoformat(),
            execution_mode=execution_mode,
        )
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self.save_arena_config(arena_cfg)
        self.save_arena_state(
            ArenaState(
                initial_equity=arena_cfg.total_seed_capital,
                peak_equity=arena_cfg.total_seed_capital,
            )
        )

        arm_summaries: list[dict[str, Any]] = []
        for arm_def in arena_cfg.arms:
            arm_path = self.arm_dir(arm_def.arm_id)
            arm_path.mkdir(parents=True, exist_ok=True)
            arm_cfg = arm_configs[arm_def.arm_id]
            arm_mgr = MockExperimentManager(
                settings=self.settings,
                base_dir=arm_path,
                intel_service=self.intel_service,
                report_store=ReportBlobStore(
                    self.settings, local_dir=arm_path, cloud_enabled=False
                ),
            )
            arm_mgr.save_config(arm_cfg)
            arm_mgr.save_state(
                ExperimentState(
                    initial_equity=arm_def.initial_capital,
                    peak_equity=arm_def.initial_capital,
                )
            )
            ledger = HybridMockLedger(
                account_no=f"HYB-ARENA-{arm_def.arm_id.upper()}",
                initial_cash=arm_def.initial_capital,
                cash=arm_def.initial_capital,
            )
            _atomic_write_text(arm_mgr.ledger_path, ledger.model_dump_json(indent=2))
            arm_summaries.append(
                {
                    "arm_id": arm_def.arm_id,
                    "label": arm_def.label,
                    "strategy": arm_cfg.strategy.value,
                    "initial_capital": arm_def.initial_capital,
                    "auto_tune": arm_cfg.auto_tune,
                    "eod_flatten": arm_cfg.eod_flatten,
                    "params_summary": _summarize_arm_params(arm_cfg),
                }
            )

        return {
            "status": "ARENA_INITIALIZED",
            "arena_id": arena_cfg.arena_id,
            "start_date": arena_cfg.start_date,
            "end_date": arena_cfg.end_date,
            "total_seed_capital": arena_cfg.total_seed_capital,
            "per_arm_capital": round(arena_cfg.total_seed_capital / len(arena_cfg.arms), 2),
            "backup_dir": backup_dir_str,
            "arms": arm_summaries,
        }

    @staticmethod
    def _aggregate_positions(arm_accounts: list[AccountSummary]) -> list[Position]:
        buckets: dict[str, dict[str, Any]] = {}
        for acct in arm_accounts:
            for pos in acct.positions:
                if pos.quantity <= 0:
                    continue
                entry = buckets.get(pos.symbol)
                if entry is None:
                    buckets[pos.symbol] = {
                        "symbol": pos.symbol,
                        "name": pos.name,
                        "quantity": pos.quantity,
                        "cost_basis": pos.avg_price * pos.quantity,
                        "current_price": pos.current_price,
                        "market_value": pos.market_value,
                        "unrealized_pnl": pos.unrealized_pnl,
                    }
                else:
                    entry["quantity"] += pos.quantity
                    entry["cost_basis"] += pos.avg_price * pos.quantity
                    if pos.current_price > 0:
                        entry["current_price"] = pos.current_price
                    entry["market_value"] += pos.market_value
                    entry["unrealized_pnl"] += pos.unrealized_pnl

        aggregated: list[Position] = []
        for entry in buckets.values():
            qty = int(entry["quantity"])
            avg_px = entry["cost_basis"] / qty if qty > 0 else 0.0
            cur_px = float(entry["current_price"])
            ret_pct = ((cur_px / avg_px - 1.0) * 100.0) if avg_px > 0 else 0.0
            aggregated.append(
                Position(
                    symbol=entry["symbol"],
                    name=entry["name"],
                    quantity=qty,
                    avg_price=round(avg_px, 2),
                    current_price=round(cur_px, 2),
                    market_value=round(float(entry["market_value"]), 2),
                    unrealized_pnl=round(float(entry["unrealized_pnl"]), 2),
                    return_pct=round(ret_pct, 2),
                )
            )
        aggregated.sort(key=lambda p: p.market_value, reverse=True)
        return aggregated

    async def _collect_shared_market_context(
        self,
        arena_cfg: ArenaConfig,
        shared_client: SharedMarketDataClient,
    ) -> tuple[dict[str, pd.DataFrame], dict[str, InvestorFlow], dict[str, float]]:
        frames: dict[str, pd.DataFrame] = {}
        flows: dict[str, InvestorFlow] = {}
        ref_prices: dict[str, float] = {}
        for sym in arena_cfg.symbols:
            try:
                candles = await shared_client.get_daily_candles(sym, days=240)
            except Exception:
                continue
            if not candles:
                continue
            frames[sym] = pd.DataFrame([c.model_dump() for c in candles])
            try:
                px = await shared_client.get_reference_price(sym)
                ref_prices[sym] = px if px > 0 else float(candles[-1].close)
            except Exception:
                ref_prices[sym] = float(candles[-1].close)
            try:
                flow = await shared_client.get_investor_flow(sym)
                if flow is not None:
                    flows[sym] = flow
            except Exception:
                pass
        return frames, flows, ref_prices

    async def _load_arm_snapshot(
        self,
        arm_def: ArenaArmDefinition,
        *,
        today: str,
        benchmark_cum_pct: float,
        shared_client: SharedMarketDataClient | None = None,
        live: bool = False,
    ) -> tuple[ArenaArmReport, AccountSummary, ExperimentConfig, ExperimentState]:
        arm_mgr = self._arm_manager(arm_def, shared_market_data=shared_client)
        arm_cfg = arm_mgr.load_or_init_config()
        arm_state = arm_mgr.load_state()
        ledger: HybridMockLedger | None = None
        if arm_mgr.ledger_path.exists():
            ledger = HybridMockLedger.model_validate_json(
                arm_mgr.ledger_path.read_text(encoding="utf-8")
            )

        if live and shared_client is not None:
            broker = HybridMockBroker(
                shared_client,
                arm_mgr.ledger_path,
                initial_cash=arm_def.initial_capital,
                account_no=f"HYB-ARENA-{arm_def.arm_id.upper()}",
            )
            account = await broker.get_account_summary()
        else:
            from app.experiment.cli_summary import _load_account_offline

            account = _load_account_offline(arm_mgr, ledger, arm_cfg.execution_mode)

        base_eq = arm_state.initial_equity or arm_def.initial_capital
        total_eq = account.total_equity
        invested = round(sum(p.market_value for p in account.positions), 2)
        cum_ret = ((total_eq - base_eq) / base_eq * 100.0) if base_eq > 0 else 0.0

        latest_snap = arm_state.daily_snapshots[-1] if arm_state.daily_snapshots else None
        if latest_snap is not None and latest_snap.date == today:
            daily_ret = latest_snap.daily_return_pct
        else:
            prior = [s for s in arm_state.daily_snapshots if s.date < today]
            prev_eq = prior[-1].total_equity if prior else base_eq
            daily_ret = ((total_eq - prev_eq) / prev_eq * 100.0) if prev_eq > 0 else 0.0

        peak_eq = max(arm_state.peak_equity, total_eq, base_eq)
        mdd_pct = ((peak_eq - total_eq) / peak_eq * 100.0) if peak_eq > 0 else 0.0
        alpha_pct = cum_ret - benchmark_cum_pct

        today_actions = [log for log in arm_state.trade_logs if log.date == today]
        trade_actions = {
            "ORDER_BUY",
            "ORDER_SELL",
            "STOP_LOSS",
            "TRAILING_STOP",
            "INTEL_RISK_EXIT",
            "EOD_FLATTEN",
        }
        trades_today = sum(1 for log in today_actions if log.action in trade_actions)

        today_pm = next(
            (pm for pm in reversed(arm_state.post_mortems) if pm.date == today),
            None,
        )
        today_tuning = next(
            (t for t in reversed(arm_state.tuning_history) if t.date == today),
            None,
        )

        arm_report = ArenaArmReport(
            rank=1,
            arm_id=arm_def.arm_id,
            label=arm_def.label,
            description=arm_def.description,
            strategy=arm_cfg.strategy.value,
            strategy_label=STRATEGY_LABELS.get(arm_cfg.strategy, arm_cfg.strategy.value),
            initial_capital=round(base_eq, 2),
            total_equity=round(total_eq, 2),
            cash=round(account.cash, 2),
            invested_value=invested,
            realized_pnl=round(ledger.realized_pnl, 2) if ledger is not None else 0.0,
            unrealized_pnl=round(account.unrealized_pnl, 2),
            total_fees_paid=round(ledger.total_fees_paid, 2) if ledger is not None else 0.0,
            daily_return_pct=round(daily_ret, 2),
            cumulative_return_pct=round(cum_ret, 2),
            alpha_pct=round(alpha_pct, 2),
            mdd_pct=round(mdd_pct, 2),
            open_positions_count=len(account.positions),
            trades_today=trades_today,
            total_trades=len(ledger.orders) if ledger is not None else 0,
            post_mortem_grade=today_pm.overall_grade if today_pm is not None else "",
            hit_rate_pct=today_pm.hit_rate_pct if today_pm is not None else None,
            tuning_action=today_tuning.action if today_tuning is not None else "",
            eod_flatten=arm_cfg.eod_flatten,
            auto_tune=arm_cfg.auto_tune,
            params_summary=_summarize_arm_params(arm_cfg),
            positions=list(account.positions),
            today_actions=today_actions,
            daily_snapshots=list(arm_state.daily_snapshots),
        )
        return arm_report, account, arm_cfg, arm_state

    async def _collect_arena_summary(
        self,
        arena_cfg: ArenaConfig,
        arena_state: ArenaState,
        *,
        today: str,
        ref_prices: dict[str, float],
        frames: dict[str, pd.DataFrame],
        shared_client: SharedMarketDataClient | None = None,
        live: bool = False,
    ) -> tuple[
        ArenaReportSummary,
        list[AccountSummary],
        dict[str, ExperimentConfig],
        dict[str, ExperimentState],
    ]:
        # Resolve benchmark baseline prices from arena state or frames
        for sym, df in frames.items():
            if not df.empty:
                arena_state.benchmark_base_prices.setdefault(sym, float(df["close"].iloc[-1]))

        bm_returns: list[float] = []
        for sym, base_p in arena_state.benchmark_base_prices.items():
            px = ref_prices.get(sym, 0.0)
            if px <= 0:
                sym_df = frames.get(sym)
                if sym_df is not None and not sym_df.empty:
                    px = float(sym_df["close"].iloc[-1])
            if base_p > 0 and px > 0:
                bm_returns.append((px / base_p - 1.0) * 100.0)
        if bm_returns:
            bm_cum_raw = sum(bm_returns) / len(bm_returns)
        elif arena_state.daily_snapshots:
            bm_cum_raw = arena_state.daily_snapshots[-1].benchmark_cum_return_pct
        else:
            bm_cum_raw = 0.0
        benchmark_cum_pct = round(bm_cum_raw, 2)

        arm_reports: list[ArenaArmReport] = []
        arm_accounts: list[AccountSummary] = []
        arm_configs: dict[str, ExperimentConfig] = {}
        arm_states: dict[str, ExperimentState] = {}

        for arm_def in arena_cfg.arms:
            rep, acct, cfg, st = await self._load_arm_snapshot(
                arm_def,
                today=today,
                benchmark_cum_pct=bm_cum_raw,
                shared_client=shared_client,
                live=live,
            )
            arm_reports.append(rep)
            arm_accounts.append(acct)
            arm_configs[arm_def.arm_id] = cfg
            arm_states[arm_def.arm_id] = st

        leaderboard = sorted(
            arm_reports,
            key=lambda a: (-a.cumulative_return_pct, a.mdd_pct, -a.alpha_pct, a.arm_id),
        )
        for idx, rep in enumerate(leaderboard, start=1):
            rep.rank = idx

        total_init = round(sum(a.initial_capital for a in leaderboard), 2)
        total_eq = round(sum(a.total_equity for a in leaderboard), 2)
        total_cash = round(sum(a.cash for a in leaderboard), 2)
        total_inv = round(sum(a.invested_value for a in leaderboard), 2)
        total_realized = round(sum(a.realized_pnl for a in leaderboard), 2)
        total_unrl = round(sum(a.unrealized_pnl for a in leaderboard), 2)
        total_fees = round(sum(a.total_fees_paid for a in leaderboard), 2)

        prior_snaps = [s for s in arena_state.daily_snapshots if s.date < today]
        prev_eq = prior_snaps[-1].total_equity if prior_snaps else (
            arena_state.initial_equity or total_init
        )
        comb_daily = ((total_eq - prev_eq) / prev_eq * 100.0) if prev_eq > 0 else 0.0
        base_eq = arena_state.initial_equity or total_init
        comb_cum = ((total_eq - base_eq) / base_eq * 100.0) if base_eq > 0 else 0.0
        comb_alpha = comb_cum - benchmark_cum_pct
        peak_eq = max(arena_state.peak_equity, total_eq, base_eq)
        comb_mdd = ((peak_eq - total_eq) / peak_eq * 100.0) if peak_eq > 0 else 0.0

        summary = ArenaReportSummary(
            arena_id=arena_cfg.arena_id,
            total_initial_capital=total_init,
            arm_count=len(leaderboard),
            total_equity=total_eq,
            total_cash=total_cash,
            total_invested_value=total_inv,
            total_realized_pnl=total_realized,
            total_unrealized_pnl=total_unrl,
            total_fees_paid=total_fees,
            combined_daily_return_pct=round(comb_daily, 2),
            combined_cumulative_return_pct=round(comb_cum, 2),
            benchmark_cum_return_pct=benchmark_cum_pct,
            combined_alpha_pct=round(comb_alpha, 2),
            combined_mdd_pct=round(comb_mdd, 2),
            leader_arm_id=leaderboard[0].arm_id if leaderboard else "",
            leaderboard=leaderboard,
        )
        return summary, arm_accounts, arm_configs, arm_states

    def _collect_tagged_actions(
        self,
        arena_cfg: ArenaConfig,
        arm_states: dict[str, ExperimentState],
        *,
        today: str,
    ) -> tuple[list[TradeActionLog], list[TradeActionLog]]:
        label_map = {a.arm_id: a.label for a in arena_cfg.arms}
        order_actions = {
            "ORDER_BUY",
            "ORDER_SELL",
            "STOP_LOSS",
            "TRAILING_STOP",
            "INTEL_RISK_EXIT",
            "EOD_FLATTEN",
            "INTEL_BLOCKED",
            "REGIME_BLOCKED",
            "CHASE_BLOCKED",
            "BLOCKED",
        }
        today_tagged: list[TradeActionLog] = []
        recent_tagged: list[TradeActionLog] = []
        for arm_id, st in arm_states.items():
            arm_lbl = label_map.get(arm_id, arm_id)
            for log in st.trade_logs:
                tagged = log.model_copy(
                    update={"detail": f"[{arm_lbl}] {log.detail}" if log.detail else f"[{arm_lbl}]"}
                )
                if log.date == today:
                    today_tagged.append(tagged)
                if log.action in order_actions:
                    recent_tagged.append(tagged)

        today_tagged.sort(key=lambda item: item.timestamp)
        recent_tagged.sort(key=lambda item: item.timestamp, reverse=True)
        return today_tagged, recent_tagged[:40]

    @staticmethod
    def _render_arena_markdown(
        *,
        arena_cfg: ArenaConfig,
        summary: ArenaReportSummary,
        today: str,
        day_number: int,
        phase: Literal["premarket", "intraday_trade", "postmarket_review"],
        primary_arm: ArenaArmDefinition,
        primary_cfg: ExperimentConfig,
        primary_state: ExperimentState,
        intel: GlobalIntelSnapshot,
        flows: dict[str, InvestorFlow],
        premarket_plan: PreMarketStrategyPlan | None = None,
        post_mortem: DailyPostMortem | None = None,
    ) -> str:
        phase_title = (
            "[1부 · 장 시작 전 전략 브리핑]"
            if phase == "premarket"
            else "[2부 · 장 마감 후 아레나 통합 보고서]"
        )
        lines: list[str] = [
            f"# 키움 5억 원 · 5전략 병렬 아레나 보고서 ({today}, Day {day_number}/30)",
            "",
            f"- **단계**: `{phase_title}` | **안전 모드**: `KIWOOM_ENV=mock` (실거래 차단)",
            (
                f"- **통합 총 평가자산**: {summary.total_equity:,.0f}원 "
                f"(시드 {summary.total_initial_capital:,.0f}원 · "
                f"예수금 {summary.total_cash:,.0f}원)"
            ),
            (
                f"- **통합 수익률**: 일간 {summary.combined_daily_return_pct:+.2f}% | "
                f"누적 {summary.combined_cumulative_return_pct:+.2f}% | "
                f"8종목 B&H 대비 Alpha {summary.combined_alpha_pct:+.2f}%p | "
                f"MDD -{summary.combined_mdd_pct:.2f}%"
            ),
            "",
            "## 5전략 아레나 리더보드 (각 1억 원 독립 운용)",
            "| 순위 | 전략 | 평가자산 | 일간 | 누적 | Alpha | MDD | 현금비중 | 보유/체결 | 등급 |",
            "| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- |",
        ]
        for arm in summary.leaderboard:
            cash_pct = (arm.cash / arm.total_equity * 100.0) if arm.total_equity > 0 else 100.0
            grade_txt = arm.post_mortem_grade or "-"
            lines.append(
                f"| {arm.rank} | **{arm.label}** (`{arm.arm_id}`) | "
                f"{arm.total_equity:,.0f}원 | {arm.daily_return_pct:+.2f}% | "
                f"{arm.cumulative_return_pct:+.2f}% | {arm.alpha_pct:+.2f}%p | "
                f"-{arm.mdd_pct:.2f}% | {cash_pct:.1f}% | "
                f"{arm.open_positions_count}종목 / {arm.trades_today}건 | {grade_txt} |"
            )

        lines.extend(["", "## 전략별 보유 포지션 및 당일 주요 체결"])
        for arm in summary.leaderboard:
            pos_txt = (
                ", ".join(
                    f"{p.name} {p.quantity}주({p.return_pct:+.2f}%)"
                    for p in arm.positions
                )
                or "전액 예수금"
            )
            lines.append(
                f"- **{arm.rank}위 {arm.label}** (`{arm.strategy}`): "
                f"보유 [{pos_txt}] · 실현 {arm.realized_pnl:+,.0f}원 · "
                f"평가 {arm.unrealized_pnl:+,.0f}원 · 수수료 {arm.total_fees_paid:,.0f}원"
            )

        if premarket_plan is not None:
            buys = ", ".join(b.name for b in premarket_plan.buy_candidates) or "없음"
            avoids = ", ".join(a.name for a in premarket_plan.avoid_or_sell_list) or "없음"
            lines.extend(
                [
                    "",
                    f"## 대표 전략({primary_arm.label}) 장전 브리핑 요약",
                    (
                        f"- **시장 스탠스**: `{premarket_plan.stance_label}` "
                        f"(`{premarket_plan.market_stance}`)"
                    ),
                    f"- **핵심 전략**: {premarket_plan.headline_summary}",
                    f"- **매수 후보**: {buys} | **주의/보류**: {avoids}",
                ]
            )

        if post_mortem is not None:
            lines.extend(
                [
                    "",
                    f"## 대표 전략({primary_arm.label}) 사후 평가 및 자율 개선",
                    f"- **종합 평가**: {post_mortem.verdict_summary}",
                ]
            )
            if post_mortem.factor_diagnostics:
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
            if post_mortem.tomorrow_reflections:
                lines.append("- **익일 반영**: " + " / ".join(post_mortem.tomorrow_reflections))

        lines.extend(
            [
                "",
                "## 글로벌 매크로 · 외국인/기관 수급",
                (
                    f"- **매크로 국면**: `{intel.regime}` (종합 `{intel.combined_score:+.2f}`, "
                    f"매수 비중 `{intel.buy_size_multiplier:.2f}x`)"
                ),
            ]
        )
        if flows:
            for sym in arena_cfg.symbols:
                fl = flows.get(sym)
                if fl is not None:
                    lines.append(
                        f"- {KOSPI8_NAME_MAP.get(sym, sym)}({sym}): {fl.summary}"
                    )

        _ = (primary_cfg, primary_state)
        return "\n".join(lines) + "\n"

    def _compose_unified_snapshot(
        self,
        *,
        today: str,
        session_type: Literal["premarket", "trade", "review", "publish"],
        arena_cfg: ArenaConfig,
        arena_state: ArenaState,
        summary: ArenaReportSummary,
        arm_accounts: list[AccountSummary],
        arm_configs: dict[str, ExperimentConfig],
        arm_states: dict[str, ExperimentState],
        intel: GlobalIntelSnapshot,
        frames: dict[str, pd.DataFrame],
        flows: dict[str, InvestorFlow],
        ref_prices: dict[str, float],
        report_markdown: str,
    ) -> PublishedReportSnapshot:
        primary_def = self._primary_arm(arena_cfg)
        primary_cfg = arm_configs[primary_def.arm_id]
        primary_state = arm_states[primary_def.arm_id]
        primary_mgr = self._arm_manager(primary_def)

        primary_today_actions = [
            log for log in primary_state.trade_logs if log.date == today
        ]
        evaluations = primary_mgr._build_symbol_evaluations(
            config=primary_cfg,
            intel=intel,
            frames=frames,
            flows=flows,
            ref_prices=ref_prices,
            today_actions=primary_today_actions,
            score_penalties=primary_state.symbol_cooldown_penalties,
        )
        today_tagged, recent_tagged = self._collect_tagged_actions(
            arena_cfg, arm_states, today=today
        )
        combined_positions = self._aggregate_positions(arm_accounts)

        account_overview = ReportAccountOverview(
            account_label=(
                f"5전략 아레나 통합 ({summary.total_initial_capital / 100_000_000:.0f}억 원 · "
                f"{summary.arm_count}전략)"
            ),
            total_equity=summary.total_equity,
            cash=summary.total_cash,
            invested_value=summary.total_invested_value,
            unrealized_pnl=summary.total_unrealized_pnl,
            daily_return_pct=summary.combined_daily_return_pct,
            cumulative_return_pct=summary.combined_cumulative_return_pct,
            benchmark_cum_return_pct=summary.benchmark_cum_return_pct,
            alpha_pct=summary.combined_alpha_pct,
            mdd_pct=summary.combined_mdd_pct,
            positions=combined_positions,
        )
        strategy_summary = ReportStrategySummary(
            strategy=primary_cfg.strategy.value,
            strategy_label=(
                f"5전략 아레나 (대표: "
                f"{STRATEGY_LABELS.get(primary_cfg.strategy, primary_cfg.strategy.value)})"
            ),
            learning_window_days=primary_cfg.learning_window_days,
            news_buy_threshold=primary_cfg.news_buy_threshold,
            news_sell_threshold=primary_cfg.news_sell_threshold,
            news_weight=primary_cfg.news_weight,
            flow_weight=primary_cfg.flow_weight,
            global_weight=primary_cfg.global_weight,
            price_weight=primary_cfg.price_weight,
            stop_loss_atr_mult=primary_cfg.stop_loss_atr_mult,
            trailing_stop_atr_mult=primary_cfg.trailing_stop_atr_mult,
            target_volatility_pct=primary_cfg.target_volatility_pct,
            use_regime_filter=primary_cfg.use_regime_filter,
            use_global_intel=primary_cfg.use_global_intel,
            use_investor_flow=primary_cfg.use_investor_flow,
        )

        if session_type == "premarket":
            report_phase: Literal["premarket", "intraday_trade", "postmarket_review"] = (
                "premarket"
            )
        elif session_type == "trade":
            report_phase = "intraday_trade"
        elif session_type == "publish" and not arena_state.daily_snapshots and (
            primary_state.latest_premarket_plan is not None
        ):
            report_phase = "premarket"
        else:
            report_phase = "postmarket_review"

        resolved_plan = (
            primary_state.latest_premarket_plan
            if primary_state.latest_premarket_plan is not None
            and primary_state.latest_premarket_plan.date == today
            else None
        )
        resolved_pm = next(
            (pm for pm in reversed(primary_state.post_mortems) if pm.date == today),
            primary_state.post_mortems[-1] if primary_state.post_mortems else None,
        )
        available_dates = sorted(
            {s.date for s in arena_state.daily_snapshots} | {today}, reverse=True
        )
        daily_snaps = list(arena_state.daily_snapshots)

        return PublishedReportSnapshot(
            available=True,
            source="local_disk",
            experiment_id=arena_cfg.arena_id,
            published_at=datetime.now(tz=UTC).isoformat(),
            report_date=today,
            day_number=self._day_number(arena_cfg, today),
            total_days=30,
            start_date=arena_cfg.start_date,
            end_date=arena_cfg.end_date,
            last_session_type=session_type,
            report_phase=report_phase,
            premarket_plan=resolved_plan,
            latest_post_mortem=resolved_pm,
            post_mortem_history=list(primary_state.post_mortems[-14:]),
            account=account_overview,
            strategy=strategy_summary,
            global_intel=intel,
            symbol_evaluations=evaluations,
            today_actions=today_tagged,
            recent_orders=recent_tagged,
            daily_snapshots=daily_snaps,
            tuning_history=list(primary_state.tuning_history),
            available_dates=available_dates,
            report_markdown=report_markdown,
            arena=summary,
        )

    async def run_premarket_briefing(
        self,
        *,
        now_kst: datetime | None = None,
        arm_id: str | None = None,
    ) -> dict[str, Any]:
        """Run premarket briefing across 5 arms sharing 1x market data & 1x publish."""
        assert_mock_only(self.settings)
        now = (now_kst or datetime.now(tz=KST)).astimezone(KST)
        today = now.date().isoformat()
        arena_cfg = self.load_arena_config()
        arena_state = self.load_arena_state()
        targets = self._resolve_target_arms(arena_cfg, arm_id)

        shared_client, should_close = self._open_shared_market_data()
        try:
            intel = await self.intel_service.get_snapshot(force_refresh=True)
            arm_results: dict[str, Any] = {}
            for arm_def in targets:
                arm_mgr = self._arm_manager(arm_def, shared_market_data=shared_client)
                arm_results[arm_def.arm_id] = await arm_mgr.run_premarket_briefing(
                    now_kst=now,
                    shared_intel=intel,
                    publish=False,
                )
            if arm_id is not None:
                return {"arena_mode": True, "arm_id": arm_id, **arm_results[arm_id]}

            frames, flows, ref_prices = await self._collect_shared_market_context(
                arena_cfg, shared_client
            )
            summary, arm_accounts, arm_configs, arm_states = (
                await self._collect_arena_summary(
                    arena_cfg,
                    arena_state,
                    today=today,
                    ref_prices=ref_prices,
                    frames=frames,
                    shared_client=shared_client,
                    live=True,
                )
            )
            if arena_state.initial_equity <= 0 and summary.total_equity > 0:
                arena_state.initial_equity = summary.total_equity
            if summary.total_equity > arena_state.peak_equity:
                arena_state.peak_equity = summary.total_equity
            self.save_arena_state(arena_state)

            primary_def = self._primary_arm(arena_cfg)
            primary_cfg = arm_configs[primary_def.arm_id]
            primary_state = arm_states[primary_def.arm_id]
            day_num = self._day_number(arena_cfg, today)
            report_md = self._render_arena_markdown(
                arena_cfg=arena_cfg,
                summary=summary,
                today=today,
                day_number=day_num,
                phase="premarket",
                primary_arm=primary_def,
                primary_cfg=primary_cfg,
                primary_state=primary_state,
                intel=intel,
                flows=flows,
                premarket_plan=primary_state.latest_premarket_plan,
            )
            premarket_path = self.reports_dir / f"{today}-premarket.md"
            daily_path = self.reports_dir / f"{today}.md"
            _atomic_write_text(premarket_path, report_md)
            _atomic_write_text(daily_path, report_md)

            pub_snap = self._compose_unified_snapshot(
                today=today,
                session_type="premarket",
                arena_cfg=arena_cfg,
                arena_state=arena_state,
                summary=summary,
                arm_accounts=arm_accounts,
                arm_configs=arm_configs,
                arm_states=arm_states,
                intel=intel,
                frames=frames,
                flows=flows,
                ref_prices=ref_prices,
                report_markdown=report_md,
            )
            publish_res = await self.report_store.publish_snapshot(pub_snap)
            return {
                "status": "PREMARKET_BRIEFED",
                "arena_mode": True,
                "date": today,
                "day_number": day_num,
                "total_equity": summary.total_equity,
                "arms": arm_results,
                "arena": summary.model_dump(),
                "report_path": str(daily_path),
                "premarket_report_path": str(premarket_path),
                "publish": publish_res,
            }
        finally:
            if should_close:
                await shared_client.aclose()

    async def run_trade_session(
        self,
        *,
        dry_run: bool = False,
        force_hours: bool = False,
        now_kst: datetime | None = None,
        arm_id: str | None = None,
    ) -> dict[str, Any]:
        """Execute one intraday trading pass across 5 arms sharing 1x market data."""
        assert_mock_only(self.settings)
        now = (now_kst or datetime.now(tz=KST)).astimezone(KST)
        today = now.date().isoformat()
        arena_cfg = self.load_arena_config()
        arena_state = self.load_arena_state()
        targets = self._resolve_target_arms(arena_cfg, arm_id)

        if today > arena_cfg.end_date:
            return {
                "status": "COMPLETED",
                "arena_mode": True,
                "date": today,
                "experiment_id": arena_cfg.arena_id,
                "message": f"30-day arena experiment ended on {arena_cfg.end_date}.",
            }

        if not dry_run and not force_hours and not is_krx_regular_hours(now):
            return {
                "status": "OUTSIDE_MARKET_HOURS",
                "arena_mode": True,
                "date": today,
                "time_kst": now.strftime("%H:%M:%S"),
                "message": "KRX regular market hours (09:00-15:25 KST) inactive.",
            }

        shared_client, should_close = self._open_shared_market_data()
        try:
            intel = await self.intel_service.get_snapshot()
            arm_results: dict[str, Any] = {}
            for arm_def in targets:
                arm_mgr = self._arm_manager(arm_def, shared_market_data=shared_client)
                arm_results[arm_def.arm_id] = await arm_mgr.run_trade_session(
                    dry_run=dry_run,
                    force_hours=True,
                    now_kst=now,
                    shared_intel=intel,
                    publish=False,
                )
            if arm_id is not None:
                return {"arena_mode": True, "arm_id": arm_id, **arm_results[arm_id]}

            frames, flows, ref_prices = await self._collect_shared_market_context(
                arena_cfg, shared_client
            )
            summary, arm_accounts, arm_configs, arm_states = (
                await self._collect_arena_summary(
                    arena_cfg,
                    arena_state,
                    today=today,
                    ref_prices=ref_prices,
                    frames=frames,
                    shared_client=shared_client,
                    live=not dry_run,
                )
            )

            publish_res: dict[str, Any] | None = None
            if not dry_run:
                if arena_state.initial_equity <= 0 and summary.total_equity > 0:
                    arena_state.initial_equity = summary.total_equity
                if summary.total_equity > arena_state.peak_equity:
                    arena_state.peak_equity = summary.total_equity
                self.save_arena_state(arena_state)

                primary_def = self._primary_arm(arena_cfg)
                primary_cfg = arm_configs[primary_def.arm_id]
                primary_state = arm_states[primary_def.arm_id]
                day_num = self._day_number(arena_cfg, today)
                md_path = self.reports_dir / f"{today}.md"
                report_md = (
                    md_path.read_text(encoding="utf-8")
                    if md_path.exists()
                    else self._render_arena_markdown(
                        arena_cfg=arena_cfg,
                        summary=summary,
                        today=today,
                        day_number=day_num,
                        phase="intraday_trade",
                        primary_arm=primary_def,
                        primary_cfg=primary_cfg,
                        primary_state=primary_state,
                        intel=intel,
                        flows=flows,
                        premarket_plan=primary_state.latest_premarket_plan,
                    )
                )
                pub_snap = self._compose_unified_snapshot(
                    today=today,
                    session_type="trade",
                    arena_cfg=arena_cfg,
                    arena_state=arena_state,
                    summary=summary,
                    arm_accounts=arm_accounts,
                    arm_configs=arm_configs,
                    arm_states=arm_states,
                    intel=intel,
                    frames=frames,
                    flows=flows,
                    ref_prices=ref_prices,
                    report_markdown=report_md,
                )
                publish_res = await self.report_store.publish_snapshot(pub_snap)

            return {
                "status": "DRY_RUN" if dry_run else "EXECUTED",
                "arena_mode": True,
                "date": today,
                "day_number": self._day_number(arena_cfg, today),
                "total_equity": summary.total_equity,
                "total_cash": summary.total_cash,
                "arms": arm_results,
                "leaderboard": [a.model_dump() for a in summary.leaderboard],
                "publish": publish_res,
            }
        finally:
            if should_close:
                await shared_client.aclose()

    def _upsert_arena_changelog(
        self, snapshot: DailySnapshot, summary: ArenaReportSummary
    ) -> None:
        header = (
            "# 30일 5억 원 · 5전략 아레나 변경 이력\n\n"
            "| 날짜 | Day | 1위 전략 | 통합 수익률 | Alpha | MDD | 리더 상세 |\n"
            "| --- | ---: | --- | ---: | ---: | ---: | --- |\n"
        )
        leader = summary.leaderboard[0] if summary.leaderboard else None
        leader_txt = (
            f"{leader.label} ({leader.cumulative_return_pct:+.2f}%)"
            if leader is not None
            else "-"
        )
        new_row = (
            f"| {snapshot.date} | {snapshot.day_number}/30 | {summary.leader_arm_id} | "
            f"{snapshot.cumulative_return_pct:+.2f}% | {snapshot.alpha_pct:+.2f}%p | "
            f"-{snapshot.mdd_pct:.2f}% | {leader_txt} |"
        )
        existing_rows: list[str] = []
        if self.changelog_path.exists():
            for line in self.changelog_path.read_text(encoding="utf-8").splitlines():
                if line.startswith("| 20") and not line.startswith(f"| {snapshot.date} |"):
                    existing_rows.append(line)
        existing_rows.append(new_row)
        _atomic_write_text(self.changelog_path, header + "\n".join(existing_rows) + "\n")

    async def run_review_and_improve(
        self,
        *,
        now_kst: datetime | None = None,
        arm_id: str | None = None,
    ) -> dict[str, Any]:
        """Run EOD post-mortem across 5 arms and publish unified leaderboard report."""
        assert_mock_only(self.settings)
        now = (now_kst or datetime.now(tz=KST)).astimezone(KST)
        today = now.date().isoformat()
        arena_cfg = self.load_arena_config()
        arena_state = self.load_arena_state()
        targets = self._resolve_target_arms(arena_cfg, arm_id)

        shared_client, should_close = self._open_shared_market_data()
        try:
            intel = await self.intel_service.get_snapshot()
            arm_results: dict[str, Any] = {}
            for arm_def in targets:
                arm_mgr = self._arm_manager(arm_def, shared_market_data=shared_client)
                arm_results[arm_def.arm_id] = await arm_mgr.run_review_and_improve(
                    now_kst=now,
                    shared_intel=intel,
                    publish=False,
                )
            if arm_id is not None:
                return {"arena_mode": True, "arm_id": arm_id, **arm_results[arm_id]}

            frames, flows, ref_prices = await self._collect_shared_market_context(
                arena_cfg, shared_client
            )
            summary, arm_accounts, arm_configs, arm_states = (
                await self._collect_arena_summary(
                    arena_cfg,
                    arena_state,
                    today=today,
                    ref_prices=ref_prices,
                    frames=frames,
                    shared_client=shared_client,
                    live=True,
                )
            )

            if arena_state.initial_equity <= 0 and summary.total_equity > 0:
                arena_state.initial_equity = summary.total_equity
            if summary.total_equity > arena_state.peak_equity:
                arena_state.peak_equity = summary.total_equity

            primary_def = self._primary_arm(arena_cfg)
            primary_cfg = arm_configs[primary_def.arm_id]
            primary_state = arm_states[primary_def.arm_id]
            day_num = self._day_number(arena_cfg, today)
            combined_positions = self._aggregate_positions(arm_accounts)
            combined_snapshot = DailySnapshot(
                date=today,
                day_number=day_num,
                strategy=primary_cfg.strategy,
                total_equity=summary.total_equity,
                cash=summary.total_cash,
                unrealized_pnl=summary.total_unrealized_pnl,
                daily_return_pct=summary.combined_daily_return_pct,
                cumulative_return_pct=summary.combined_cumulative_return_pct,
                benchmark_cum_return_pct=summary.benchmark_cum_return_pct,
                alpha_pct=summary.combined_alpha_pct,
                mdd_pct=summary.combined_mdd_pct,
                open_positions_count=len(combined_positions),
                trades_today=sum(a.trades_today for a in summary.leaderboard),
            )
            arena_state.daily_snapshots = [
                s for s in arena_state.daily_snapshots if s.date != today
            ]
            arena_state.daily_snapshots.append(combined_snapshot)
            arena_state.daily_snapshots.sort(key=lambda s: s.date)
            self.save_arena_state(arena_state)

            primary_pm = next(
                (pm for pm in reversed(primary_state.post_mortems) if pm.date == today),
                primary_state.post_mortems[-1] if primary_state.post_mortems else None,
            )
            primary_tuning = next(
                (t for t in reversed(primary_state.tuning_history) if t.date == today),
                primary_state.tuning_history[-1] if primary_state.tuning_history else None,
            )

            report_md = self._render_arena_markdown(
                arena_cfg=arena_cfg,
                summary=summary,
                today=today,
                day_number=day_num,
                phase="postmarket_review",
                primary_arm=primary_def,
                primary_cfg=primary_cfg,
                primary_state=primary_state,
                intel=intel,
                flows=flows,
                premarket_plan=primary_state.latest_premarket_plan,
                post_mortem=primary_pm,
            )
            report_path = self.reports_dir / f"{today}.md"
            _atomic_write_text(report_path, report_md)
            self._upsert_arena_changelog(combined_snapshot, summary)

            pub_snap = self._compose_unified_snapshot(
                today=today,
                session_type="review",
                arena_cfg=arena_cfg,
                arena_state=arena_state,
                summary=summary,
                arm_accounts=arm_accounts,
                arm_configs=arm_configs,
                arm_states=arm_states,
                intel=intel,
                frames=frames,
                flows=flows,
                ref_prices=ref_prices,
                report_markdown=report_md,
            )
            publish_res = await self.report_store.publish_snapshot(pub_snap)

            primary_res = arm_results.get(primary_def.arm_id)
            return {
                "status": "REVIEWED",
                "arena_mode": True,
                "date": today,
                "day_number": day_num,
                "snapshot": combined_snapshot.model_dump(),
                "tuning": primary_tuning.model_dump() if primary_tuning else (
                    primary_res.get("tuning") if primary_res else None
                ),
                "post_mortem": primary_pm.model_dump() if primary_pm else (
                    primary_res.get("post_mortem") if primary_res else None
                ),
                "arena": summary.model_dump(),
                "arms": arm_results,
                "report_path": str(report_path),
                "publish": publish_res,
            }
        finally:
            if should_close:
                await shared_client.aclose()

    async def publish_latest_snapshot(
        self, *, now_kst: datetime | None = None
    ) -> dict[str, Any]:
        """Mark all 5 arms to latest quotes and publish unified snapshot to Vercel Blob."""
        assert_mock_only(self.settings)
        now = (now_kst or datetime.now(tz=KST)).astimezone(KST)
        today = now.date().isoformat()
        arena_cfg = self.load_arena_config()
        arena_state = self.load_arena_state()

        shared_client, should_close = self._open_shared_market_data()
        try:
            intel = await self.intel_service.get_snapshot()
            frames, flows, ref_prices = await self._collect_shared_market_context(
                arena_cfg, shared_client
            )
            summary, arm_accounts, arm_configs, arm_states = (
                await self._collect_arena_summary(
                    arena_cfg,
                    arena_state,
                    today=today,
                    ref_prices=ref_prices,
                    frames=frames,
                    shared_client=shared_client,
                    live=True,
                )
            )
            primary_def = self._primary_arm(arena_cfg)
            primary_cfg = arm_configs[primary_def.arm_id]
            primary_state = arm_states[primary_def.arm_id]
            day_num = self._day_number(arena_cfg, today)
            md_path = self.reports_dir / f"{today}.md"
            report_md = (
                md_path.read_text(encoding="utf-8")
                if md_path.exists()
                else self._render_arena_markdown(
                    arena_cfg=arena_cfg,
                    summary=summary,
                    today=today,
                    day_number=day_num,
                    phase="postmarket_review",
                    primary_arm=primary_def,
                    primary_cfg=primary_cfg,
                    primary_state=primary_state,
                    intel=intel,
                    flows=flows,
                    premarket_plan=primary_state.latest_premarket_plan,
                )
            )
            pub_snap = self._compose_unified_snapshot(
                today=today,
                session_type="publish",
                arena_cfg=arena_cfg,
                arena_state=arena_state,
                summary=summary,
                arm_accounts=arm_accounts,
                arm_configs=arm_configs,
                arm_states=arm_states,
                intel=intel,
                frames=frames,
                flows=flows,
                ref_prices=ref_prices,
                report_markdown=report_md,
            )
            publish_res = await self.report_store.publish_snapshot(pub_snap)
            return {
                "status": "PUBLISHED",
                "arena_mode": True,
                "date": today,
                "arena": summary.model_dump(),
                "publish": publish_res,
            }
        finally:
            if should_close:
                await shared_client.aclose()

    def get_status(self) -> dict[str, Any]:
        """Return read-only arena status preserving top-level experiment_id and mock_only."""
        if not self.arena_config_path.exists():
            return {
                "initialized": False,
                "experiment_id": "mock-30d",
                "mock_only": self.settings.kiwoom_env == "mock"
                and not self.settings.live_trading_enabled,
                "arena_enabled": False,
            }
        arena_cfg = self.load_arena_config()
        arena_state = self.load_arena_state()
        arms_status: list[dict[str, Any]] = []
        total_eq = 0.0
        for arm_def in arena_cfg.arms:
            arm_mgr = self._arm_manager(arm_def)
            arm_cfg = arm_mgr.load_or_init_config()
            arm_st = arm_mgr.load_state()
            ledger_eq = arm_def.initial_capital
            if arm_mgr.ledger_path.exists():
                ledger = HybridMockLedger.model_validate_json(
                    arm_mgr.ledger_path.read_text(encoding="utf-8")
                )
                mkt = sum(
                    p.quantity * (p.last_price if p.last_price > 0 else p.avg_price)
                    for p in ledger.positions.values()
                    if p.quantity > 0
                )
                ledger_eq = round(ledger.cash + mkt, 2)
            total_eq += ledger_eq
            arms_status.append(
                {
                    "arm_id": arm_def.arm_id,
                    "label": arm_def.label,
                    "strategy": arm_cfg.strategy.value,
                    "initial_capital": arm_def.initial_capital,
                    "total_equity": ledger_eq,
                    "days_recorded": len(arm_st.daily_snapshots),
                    "eod_flatten": arm_cfg.eod_flatten,
                    "auto_tune": arm_cfg.auto_tune,
                }
            )
        latest_snap = arena_state.daily_snapshots[-1] if arena_state.daily_snapshots else None
        return {
            "initialized": True,
            "experiment_id": arena_cfg.arena_id,
            "mock_only": self.settings.kiwoom_env == "mock"
            and not self.settings.live_trading_enabled,
            "arena_enabled": True,
            "start_date": arena_cfg.start_date,
            "end_date": arena_cfg.end_date,
            "days_recorded": len(arena_state.daily_snapshots),
            "total_days": 30,
            "total_seed_capital": arena_cfg.total_seed_capital,
            "arm_count": len(arena_cfg.arms),
            "total_equity": round(total_eq, 2),
            "latest_snapshot": latest_snap.model_dump() if latest_snap else None,
            "arms": arms_status,
        }
