from __future__ import annotations

from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from app.broker.paper_broker import PaperBroker
from app.config import LiveTradingDisabledError, Settings
from app.experiment.arena import ArenaExperimentManager, SharedMarketDataClient
from app.experiment.cli_summary import build_arena_terminal_summary
from app.experiment.manager import MockExperimentManager
from app.experiment.models import ExperimentConfig, PublishedReportSnapshot
from app.experiment.report_store import ReportBlobStore
from app.market_intel.service import GlobalMarketIntelService
from app.models.schemas import Candle

KST = ZoneInfo("Asia/Seoul")


def _mock_settings() -> Settings:
    return Settings(
        broker_mode="paper",
        kiwoom_env="mock",
        live_trading_enabled=False,
        blob_read_write_token="",
        blob_store_id="",
        initial_paper_cash=100_000_000.0,
        max_single_order_krw=35_000_000.0,
        max_daily_loss_pct=3.0,
        max_position_weight_pct=40.0,
    )


def _seed_bullish_samsung(broker: PaperBroker) -> None:
    c_list = broker._candles["005930"]
    base_close = c_list[-2].close
    for i in range(-25, -1):
        c_list[i] = c_list[i].model_copy(
            update={"close": base_close * (1.0 + (i + 25) * 0.002), "open": base_close}
        )
    breakout_px = round(c_list[-2].close * 1.06, 0)
    c_list[-1] = Candle(
        date=c_list[-1].date,
        open=c_list[-2].close,
        high=breakout_px * 1.01,
        low=c_list[-2].close * 0.99,
        close=breakout_px,
        volume=2_500_000,
    )
    broker._quotes["005930"] = broker._quotes["005930"].model_copy(update={"price": breakout_px})


async def test_arena_init_500m_backup_and_safety_locks(tmp_path: Path) -> None:
    # Live safety locks must block all arena operations
    live_settings = Settings(kiwoom_env="live", live_trading_enabled=False)
    live_mgr = ArenaExperimentManager(live_settings, base_dir=tmp_path)
    with pytest.raises(LiveTradingDisabledError):
        live_mgr.init_arena(500_000_000.0)
    with pytest.raises(LiveTradingDisabledError):
        await live_mgr.run_premarket_briefing()
    with pytest.raises(LiveTradingDisabledError):
        await live_mgr.run_trade_session()
    with pytest.raises(LiveTradingDisabledError):
        await live_mgr.run_review_and_improve()
    with pytest.raises(LiveTradingDisabledError):
        await live_mgr.publish_latest_snapshot()

    # Seed legacy single-arm files and old daily report
    settings = _mock_settings()
    legacy_mgr = MockExperimentManager(
        settings,
        base_dir=tmp_path,
        intel_service=GlobalMarketIntelService(enabled=False),
    )
    legacy_mgr.save_config(
        ExperimentConfig(start_date="2026-12-10", end_date="2027-01-09")
    )
    (tmp_path / "reports").mkdir(parents=True, exist_ok=True)
    old_report = tmp_path / "reports" / "2026-12-10.md"
    old_report.write_text("# Old Single Arm Report\n", encoding="utf-8")

    arena_mgr = ArenaExperimentManager(
        settings,
        base_dir=tmp_path,
        intel_service=GlobalMarketIntelService(enabled=False),
    )
    init_res = arena_mgr.init_arena(
        500_000_000.0, now_kst=datetime(2026, 12, 12, 18, 0, tzinfo=KST)
    )
    assert init_res["status"] == "ARENA_INITIALIZED"
    assert init_res["total_seed_capital"] == 500_000_000.0
    assert init_res["per_arm_capital"] == 100_000_000.0
    assert len(init_res["arms"]) == 5
    assert init_res["backup_dir"] is not None
    assert (Path(init_res["backup_dir"]) / "config.json").exists()
    assert old_report.exists()

    arm_ids = {arm["arm_id"] for arm in init_res["arms"]}
    assert arm_ids == {
        "adaptive_news",
        "mean_reversion",
        "intraday_flat",
        "volatility_breakout",
        "dual_momentum",
    }
    for a_id in arm_ids:
        assert (tmp_path / "arms" / a_id / "config.json").exists()
        assert (tmp_path / "arms" / a_id / "state.json").exists()
        assert (tmp_path / "arms" / a_id / "paper_ledger.json").exists()

    # Double init without --reset must raise ValueError
    with pytest.raises(ValueError, match="already initialized"):
        arena_mgr.init_arena(500_000_000.0)

    # --reset succeeds cleanly
    reset_res = arena_mgr.init_arena(500_000_000.0, reset=True)
    assert reset_res["status"] == "ARENA_INITIALIZED"


async def test_shared_market_data_client_fetches_once_across_5_arms(tmp_path: Path) -> None:
    broker = PaperBroker(initial_cash=500_000_000.0)
    candle_calls: list[str] = []
    orig_get_candles = broker.get_daily_candles

    async def counting_get_candles(symbol: str, days: int = 90):
        candle_calls.append(symbol)
        return await orig_get_candles(symbol, days=days)

    broker.get_daily_candles = counting_get_candles  # type: ignore[method-assign]

    settings = _mock_settings()
    arena_mgr = ArenaExperimentManager(
        settings,
        base_dir=tmp_path,
        market_data_client=broker,
        intel_service=GlobalMarketIntelService(enabled=False),
        report_store=ReportBlobStore(settings, local_dir=tmp_path, cloud_enabled=False),
    )
    arena_mgr.init_arena(
        500_000_000.0, now_kst=datetime(2026, 12, 10, 8, 0, tzinfo=KST)
    )

    await arena_mgr.run_premarket_briefing(
        now_kst=datetime(2026, 12, 10, 8, 30, tzinfo=KST)
    )
    # 8 KOSPI symbols fetched exactly 1x (not 5x8=40) across all 5 arms + context
    assert len(candle_calls) == 8

    candle_calls.clear()
    await arena_mgr.run_trade_session(
        dry_run=True, now_kst=datetime(2026, 12, 10, 9, 20, tzinfo=KST)
    )
    assert len(candle_calls) == 8

    # Direct proxy sanity check for unimplemented order methods
    proxy = SharedMarketDataClient(broker)
    with pytest.raises(NotImplementedError):
        await proxy.get_account_summary()


async def test_intraday_flat_eod_flatten_vs_carryover_arms(tmp_path: Path) -> None:
    broker = PaperBroker(initial_cash=500_000_000.0)
    _seed_bullish_samsung(broker)

    settings = _mock_settings()
    arena_mgr = ArenaExperimentManager(
        settings,
        base_dir=tmp_path,
        market_data_client=broker,
        intel_service=GlobalMarketIntelService(enabled=False),
        report_store=ReportBlobStore(settings, local_dir=tmp_path, cloud_enabled=False),
    )
    arena_mgr.init_arena(
        500_000_000.0, now_kst=datetime(2026, 12, 10, 8, 0, tzinfo=KST)
    )

    morning_res = await arena_mgr.run_trade_session(
        now_kst=datetime(2026, 12, 10, 9, 20, tzinfo=KST)
    )
    assert morning_res["status"] == "EXECUTED"
    flat_morning_act = next(
        a
        for a in morning_res["arms"]["intraday_flat"]["actions"]
        if a["symbol"] == "005930"
    )
    adapt_morning_act = next(
        a
        for a in morning_res["arms"]["adaptive_news"]["actions"]
        if a["symbol"] == "005930"
    )
    assert flat_morning_act["action"] == "ORDER_BUY"
    assert adapt_morning_act["action"] == "ORDER_BUY"

    # At 15:20 KST (>= 15:05), intraday_flat sells all positions via EOD_FLATTEN
    # and skips new buys via EOD_FLAT_SKIP, while adaptive_news holds overnight.
    late_res = await arena_mgr.run_trade_session(
        now_kst=datetime(2026, 12, 10, 15, 20, tzinfo=KST)
    )
    flat_late_actions = late_res["arms"]["intraday_flat"]["actions"]
    sec_flat = next(a for a in flat_late_actions if a["symbol"] == "005930")
    other_flat = next(a for a in flat_late_actions if a["symbol"] == "000660")
    assert sec_flat["action"] == "EOD_FLATTEN"
    assert other_flat["action"] == "EOD_FLAT_SKIP"

    lb_map = {row["arm_id"]: row for row in late_res["leaderboard"]}
    assert lb_map["intraday_flat"]["open_positions_count"] == 0
    assert lb_map["adaptive_news"]["open_positions_count"] >= 1


async def test_arena_end_to_end_premarket_trade_review_and_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    broker = PaperBroker(initial_cash=500_000_000.0)
    _seed_bullish_samsung(broker)

    blob_memory: dict[str, bytes] = {}

    async def fake_put_blob(
        pathname: str,
        body: bytes,
        *,
        access: str,
        content_type: str | None = None,
        add_random_suffix: bool = False,
        allow_overwrite: bool = False,
        cache_control_max_age: int | None = None,
    ) -> SimpleNamespace:
        blob_memory[pathname] = body
        return SimpleNamespace(pathname=pathname, url=f"https://blob.vercel/{pathname}")

    async def fake_get_blob(pathname: str, *, access: str) -> SimpleNamespace:
        return SimpleNamespace(body=blob_memory[pathname])

    import vercel.blob as vblob

    monkeypatch.setattr(vblob, "put_blob", fake_put_blob)
    monkeypatch.setattr(vblob, "get_blob", fake_get_blob)

    settings = Settings(
        broker_mode="paper",
        kiwoom_env="mock",
        live_trading_enabled=False,
        blob_read_write_token="vercel_blob_rw_test_tok",
        blob_store_id="store_test",
        initial_paper_cash=100_000_000.0,
        max_single_order_krw=35_000_000.0,
        max_daily_loss_pct=3.0,
        max_position_weight_pct=40.0,
    )
    store = ReportBlobStore(settings, local_dir=tmp_path)
    arena_mgr = ArenaExperimentManager(
        settings,
        base_dir=tmp_path,
        market_data_client=broker,
        intel_service=GlobalMarketIntelService(enabled=False),
        report_store=store,
    )
    arena_mgr.init_arena(
        500_000_000.0, now_kst=datetime(2026, 12, 10, 8, 0, tzinfo=KST)
    )

    pre = await arena_mgr.run_premarket_briefing(
        now_kst=datetime(2026, 12, 10, 8, 30, tzinfo=KST)
    )
    assert pre["status"] == "PREMARKET_BRIEFED"
    assert pre["publish"]["cloud_synced"] is True

    trd = await arena_mgr.run_trade_session(
        now_kst=datetime(2026, 12, 10, 9, 20, tzinfo=KST)
    )
    assert trd["status"] == "EXECUTED"
    assert trd["publish"]["cloud_synced"] is True

    rev = await arena_mgr.run_review_and_improve(
        now_kst=datetime(2026, 12, 10, 15, 45, tzinfo=KST)
    )
    assert rev["status"] == "REVIEWED"
    assert rev["arena_mode"] is True
    assert rev["publish"]["cloud_synced"] is True
    assert Path(rev["report_path"]).exists()

    arena_sum = rev["arena"]
    leaderboard = arena_sum["leaderboard"]
    assert [row["rank"] for row in leaderboard] == [1, 2, 3, 4, 5]
    assert round(sum(row["total_equity"] for row in leaderboard), 2) == round(
        arena_sum["total_equity"], 2
    )
    assert round(sum(row["cash"] for row in leaderboard), 2) == round(
        arena_sum["total_cash"], 2
    )

    # Verify cloud snapshot round-trip and no duplicate symbols in aggregated positions
    loaded = await store.load_snapshot("2026-12-10")
    assert isinstance(loaded, PublishedReportSnapshot)
    assert loaded.arena is not None
    assert loaded.arena.arm_count == 5
    pos_symbols = [p.symbol for p in loaded.account.positions]
    assert len(pos_symbols) == len(set(pos_symbols))

    # Challenger arms keep auto_tune=False & KEEP
    assert rev["arms"]["mean_reversion"]["tuning"]["action"] == "KEEP"
    assert rev["arms"]["volatility_breakout"]["tuning"]["action"] == "KEEP"

    # MockExperimentManager.get_status() delegates seamlessly while preserving contract
    delegated_status = MockExperimentManager(settings, base_dir=tmp_path).get_status()
    assert delegated_status["initialized"] is True
    assert delegated_status["experiment_id"] == "mock-30d"
    assert delegated_status["mock_only"] is True
    assert delegated_status["arena_enabled"] is True
    assert delegated_status["arm_count"] == 5

    # CLI summary tests (combined & single arm & invalid arm)
    combined_txt = await build_arena_terminal_summary(arena_mgr, color=False)
    assert "5전략 아레나 통합 현황" in combined_txt
    assert "500,000,000원" in combined_txt
    for arm_label in (
        "균형 자율학습",
        "과매도 역추세",
        "당일청산 (무이월)",
        "변동성 돌파",
        "듀얼 모멘텀",
    ):
        assert arm_label in combined_txt

    single_txt = await build_arena_terminal_summary(
        arena_mgr, arm_id="intraday_flat", color=False
    )
    assert "[아레나 전략 상세: 당일청산 (무이월) (intraday_flat)]" in single_txt

    with pytest.raises(ValueError, match="Unknown arm_id"):
        await build_arena_terminal_summary(arena_mgr, arm_id="nonexistent_arm", color=False)


async def test_arena_technical_arms_bypass_risk_off_and_single_arm_run_preserves_unified_state(
    tmp_path: Path,
) -> None:
    from app.market_intel.models import GlobalIntelSnapshot

    class _RiskOffIntelService:
        async def get_snapshot(self, *, force_refresh: bool = False) -> GlobalIntelSnapshot:
            return GlobalIntelSnapshot(
                fetched_at="2026-12-16T01:00:00Z",
                regime="RISK_OFF",
                combined_score=-0.50,
                buy_size_multiplier=0.0,
                tighten_stops=True,
                risk_off_reasons=["Test RISK_OFF"],
            )

    broker = PaperBroker(initial_cash=500_000_000.0)
    _seed_bullish_samsung(broker)
    settings = _mock_settings()
    store = ReportBlobStore(settings, local_dir=tmp_path, cloud_enabled=False)
    arena_mgr = ArenaExperimentManager(
        settings,
        base_dir=tmp_path,
        market_data_client=broker,
        intel_service=_RiskOffIntelService(),  # type: ignore[arg-type]
        report_store=store,
    )
    arena_mgr.init_arena(500_000_000.0, now_kst=datetime(2026, 12, 16, 8, 0, tzinfo=KST))

    # Check differentiated arm defaults
    from app.models.schemas import StrategyName

    adapt_cfg = ExperimentConfig.model_validate_json(
        (tmp_path / "arms" / "adaptive_news" / "config.json").read_text(encoding="utf-8")
    )
    mr_cfg = ExperimentConfig.model_validate_json(
        (tmp_path / "arms" / "mean_reversion" / "config.json").read_text(encoding="utf-8")
    )
    vb_cfg = ExperimentConfig.model_validate_json(
        (tmp_path / "arms" / "volatility_breakout" / "config.json").read_text(encoding="utf-8")
    )
    dm_cfg = ExperimentConfig.model_validate_json(
        (tmp_path / "arms" / "dual_momentum" / "config.json").read_text(encoding="utf-8")
    )
    flat_cfg = ExperimentConfig.model_validate_json(
        (tmp_path / "arms" / "intraday_flat" / "config.json").read_text(encoding="utf-8")
    )
    assert vb_cfg.use_global_intel is False and vb_cfg.use_investor_flow is False
    assert dm_cfg.use_global_intel is False and dm_cfg.use_investor_flow is False
    assert mr_cfg.strategy == StrategyName.RSI_MEAN_REVERSION
    assert mr_cfg.rsi_period == 7
    assert mr_cfg.rsi_oversold == pytest.approx(35.0)
    assert mr_cfg.rsi_overbought == pytest.approx(68.0)
    assert mr_cfg.use_regime_filter is False
    assert mr_cfg.use_global_intel is True
    assert mr_cfg.use_investor_flow is False
    assert mr_cfg.auto_tune is False
    # Clean A/B parity between adaptive_news and intraday_flat
    assert adapt_cfg.news_weight == pytest.approx(0.35)
    assert adapt_cfg.flow_weight == pytest.approx(0.25)
    assert adapt_cfg.global_weight == pytest.approx(0.20)
    assert adapt_cfg.price_weight == pytest.approx(0.20)
    assert adapt_cfg.news_buy_threshold == pytest.approx(0.18)
    assert adapt_cfg.max_intraday_chase_pct == pytest.approx(1.5)
    assert adapt_cfg.calibration_interval_days == 5
    assert flat_cfg.news_weight == pytest.approx(0.35)
    assert flat_cfg.flow_weight == pytest.approx(0.25)
    assert flat_cfg.global_weight == pytest.approx(0.20)
    assert flat_cfg.price_weight == pytest.approx(0.20)
    assert flat_cfg.news_buy_threshold == pytest.approx(0.18)
    assert flat_cfg.max_intraday_chase_pct == pytest.approx(1.5)
    assert flat_cfg.eod_entry_cutoff_hhmm == "13:30"

    # During global RISK_OFF, technical control arm still buys breakout while news arm stays blocked
    full_res = await arena_mgr.run_trade_session(
        now_kst=datetime(2026, 12, 16, 10, 20, tzinfo=KST)
    )
    vb_sec = next(
        a for a in full_res["arms"]["volatility_breakout"]["actions"] if a["symbol"] == "005930"
    )
    adapt_sec = next(
        a for a in full_res["arms"]["adaptive_news"]["actions"] if a["symbol"] == "005930"
    )
    assert vb_sec["action"] == "ORDER_BUY"
    assert adapt_sec["action"] != "ORDER_BUY"

    # Single-arm targeted run must NOT clobber unified public_report.json or arena_state.json
    pub_before = (tmp_path / "public_report.json").read_text(encoding="utf-8")
    arena_state_before = (tmp_path / "arena_state.json").read_text(encoding="utf-8")
    single_res = await arena_mgr.run_trade_session(
        arm_id="adaptive_news",
        now_kst=datetime(2026, 12, 16, 11, 20, tzinfo=KST),
    )
    assert single_res["arm_id"] == "adaptive_news"
    assert (tmp_path / "public_report.json").read_text(encoding="utf-8") == pub_before
    assert (tmp_path / "arena_state.json").read_text(encoding="utf-8") == arena_state_before


async def test_arena_mean_reversion_arm_buys_oversold_recovery_and_respects_risk_off(
    tmp_path: Path,
) -> None:
    from app.market_intel.models import GlobalIntelSnapshot

    class _RegimeIntelService:
        def __init__(self, regime: str) -> None:
            self.regime = regime

        async def get_snapshot(self, *, force_refresh: bool = False) -> GlobalIntelSnapshot:
            return GlobalIntelSnapshot(
                fetched_at="2026-12-21T01:00:00Z",
                regime=self.regime,  # type: ignore[arg-type]
                combined_score=-0.50 if self.regime == "RISK_OFF" else 0.05,
                buy_size_multiplier=0.0 if self.regime == "RISK_OFF" else 1.0,
                tighten_stops=self.regime == "RISK_OFF",
                risk_off_reasons=["Test RISK_OFF"] if self.regime == "RISK_OFF" else [],
            )

    def _seed_oversold_recovery(broker: PaperBroker) -> None:
        c_list = broker._candles["005930"]
        # Steady flat base, sharp selloff to push RSI(7) <= 35, then slight bounce > 35
        base = 80_000.0
        n = len(c_list)
        for i in range(n - 30, n - 1):
            if i < n - 10:
                px = base
            else:
                step = i - (n - 10)
                px = base * (0.985 ** (step + 1))
            c_list[i] = c_list[i].model_copy(
                update={"open": px, "high": px * 1.005, "low": px * 0.995, "close": px}
            )
        rebound_px = round(c_list[-2].close * 1.03, 0)
        c_list[-1] = Candle(
            date=c_list[-1].date,
            open=c_list[-2].close,
            high=rebound_px * 1.005,
            low=c_list[-2].close * 0.995,
            close=rebound_px,
            volume=1_500_000,
        )
        broker._quotes["005930"] = broker._quotes["005930"].model_copy(update={"price": rebound_px})

    broker = PaperBroker(initial_cash=500_000_000.0)
    _seed_oversold_recovery(broker)
    settings = _mock_settings()
    arena_mgr = ArenaExperimentManager(
        settings,
        base_dir=tmp_path,
        market_data_client=broker,
        intel_service=_RegimeIntelService("NEUTRAL"),  # type: ignore[arg-type]
        report_store=ReportBlobStore(settings, local_dir=tmp_path, cloud_enabled=False),
    )
    arena_mgr.init_arena(500_000_000.0, now_kst=datetime(2026, 12, 21, 8, 0, tzinfo=KST))

    # NEUTRAL regime: mean_reversion buys oversold recovery even though price < SMA20
    res_neutral = await arena_mgr.run_trade_session(
        arm_id="mean_reversion",
        now_kst=datetime(2026, 12, 21, 10, 20, tzinfo=KST),
    )
    mr_act = next(a for a in res_neutral["actions"] if a["symbol"] == "005930")
    assert mr_act["action"] == "ORDER_BUY"

    # RISK_OFF regime: mean_reversion blocks new buy via INTEL_BLOCKED
    broker2 = PaperBroker(initial_cash=500_000_000.0)
    _seed_oversold_recovery(broker2)
    arena_mgr2 = ArenaExperimentManager(
        settings,
        base_dir=tmp_path / "risk_off",
        market_data_client=broker2,
        intel_service=_RegimeIntelService("RISK_OFF"),  # type: ignore[arg-type]
        report_store=ReportBlobStore(
            settings, local_dir=tmp_path / "risk_off", cloud_enabled=False
        ),
    )
    arena_mgr2.init_arena(500_000_000.0, now_kst=datetime(2026, 12, 21, 8, 0, tzinfo=KST))
    res_off = await arena_mgr2.run_trade_session(
        arm_id="mean_reversion",
        now_kst=datetime(2026, 12, 21, 10, 20, tzinfo=KST),
    )
    mr_act_off = next(a for a in res_off["actions"] if a["symbol"] == "005930")
    assert mr_act_off["action"] == "INTEL_BLOCKED"

    # Terminal detail summary shows RSI(7) parameters instead of hardcoded news weights
    detail_txt = await build_arena_terminal_summary(
        arena_mgr, arm_id="mean_reversion", color=False
    )
    assert "RSI(7)" in detail_txt


async def test_arena_offline_summary_preserves_recorded_benchmark_alpha(tmp_path: Path) -> None:
    from app.experiment.models import DailySnapshot
    from app.models.schemas import StrategyName

    settings = _mock_settings()
    arena_mgr = ArenaExperimentManager(
        settings,
        base_dir=tmp_path,
        intel_service=GlobalMarketIntelService(enabled=False),
        report_store=ReportBlobStore(settings, local_dir=tmp_path, cloud_enabled=False),
    )
    arena_mgr.init_arena(500_000_000.0, now_kst=datetime(2026, 12, 14, 8, 0, tzinfo=KST))
    st = arena_mgr.load_arena_state()
    st.daily_snapshots = [
        DailySnapshot(
            date="2026-12-18",
            day_number=5,
            strategy=StrategyName.NEWS_CATALYST,
            total_equity=500_000_000.0,
            cash=500_000_000.0,
            unrealized_pnl=0.0,
            daily_return_pct=0.0,
            cumulative_return_pct=0.0,
            benchmark_cum_return_pct=-3.18,
            alpha_pct=3.18,
            mdd_pct=0.0,
            open_positions_count=0,
            trades_today=0,
        )
    ]
    arena_mgr.save_arena_state(st)

    txt = await build_arena_terminal_summary(arena_mgr, live=False, color=False)
    assert "+3.18%p" in txt
