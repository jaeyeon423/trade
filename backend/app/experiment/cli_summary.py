"""Terminal summary formatter for local Kiwoom / Hybrid mock trading status."""

from __future__ import annotations

import re
import unicodedata
from datetime import datetime
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

import pandas as pd

from app.broker.hybrid_mock import HybridMockLedger
from app.experiment.models import (
    PublishedReportSnapshot,
    TradeActionLog,
)
from app.models.schemas import AccountSummary, Position

if TYPE_CHECKING:
    from app.experiment.arena import ArenaExperimentManager
    from app.experiment.manager import MockExperimentManager

KST = ZoneInfo("Asia/Seoul")
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
_TRADE_ACTIONS = {
    "ORDER_BUY",
    "ORDER_SELL",
    "STOP_LOSS",
    "TRAILING_STOP",
    "INTEL_RISK_EXIT",
    "EOD_FLATTEN",
    "CHASE_BLOCKED",
    "BLOCKED",
}

_ACTION_LABELS: dict[str, str] = {
    "ORDER_BUY": "매수체결",
    "ORDER_SELL": "매도체결",
    "STOP_LOSS": "ATR손절",
    "TRAILING_STOP": "트레일손절",
    "INTEL_RISK_EXIT": "리스크청산",
    "EOD_FLATTEN": "당일청산",
    "EOD_FLAT_SKIP": "마감생략",
    "CHASE_BLOCKED": "추격차단",
    "BLOCKED": "주문거부",
    "HOLD": "관망",
    "SKIP_SELL": "매도보류",
    "SKIP_IDEMPOTENT": "중복방지",
    "SKIP_ALREADY_HELD": "기보유생략",
    "INTEL_BLOCKED": "매수차단",
    "REGIME_BLOCKED": "장세차단",
}


def _display_width(text: str) -> int:
    clean = _ANSI_RE.sub("", text)
    return sum(2 if unicodedata.east_asian_width(ch) in {"F", "W"} else 1 for ch in clean)


def _pad_right(text: str, width: int) -> str:
    return text + (" " * max(0, width - _display_width(text)))


def _pad_left(text: str, width: int) -> str:
    return (" " * max(0, width - _display_width(text))) + text


class _Styler:
    def __init__(self, enabled: bool) -> None:
        self.enabled = enabled

    def wrap(self, text: str, code: str) -> str:
        if not self.enabled:
            return text
        return f"\x1b[{code}m{text}\x1b[0m"

    def bold(self, text: str) -> str:
        return self.wrap(text, "1")

    def dim(self, text: str) -> str:
        return self.wrap(text, "2")

    def cyan(self, text: str) -> str:
        return self.wrap(text, "36")

    def yellow(self, text: str) -> str:
        return self.wrap(text, "33")

    def krx(self, value: float, text: str) -> str:
        if value > 0:
            return self.wrap(text, "31")  # KRX up: red
        if value < 0:
            return self.wrap(text, "34")  # KRX down: blue
        return text


def _format_kst_time(iso_str: str) -> str:
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00")).astimezone(KST)
        return dt.strftime("%m-%d %H:%M")
    except ValueError:
        return iso_str[:16]


def _load_account_offline(
    manager: MockExperimentManager,
    ledger: HybridMockLedger | None,
    execution_mode: str,
) -> AccountSummary:
    if execution_mode == "hybrid_local" and ledger is not None:
        positions: list[Position] = []
        total_mkt = 0.0
        total_unrl = 0.0
        for sym, entry in ledger.positions.items():
            if entry.quantity <= 0:
                continue
            cur_px = entry.last_price if entry.last_price > 0 else entry.avg_price
            mkt_val = round(entry.quantity * cur_px, 2)
            unrl = round((cur_px - entry.avg_price) * entry.quantity, 2)
            ret_pct = (
                round(((cur_px - entry.avg_price) / entry.avg_price * 100.0), 2)
                if entry.avg_price > 0
                else 0.0
            )
            total_mkt += mkt_val
            total_unrl += unrl
            positions.append(
                Position(
                    symbol=sym,
                    name=entry.name,
                    quantity=entry.quantity,
                    avg_price=round(entry.avg_price, 2),
                    current_price=round(cur_px, 2),
                    market_value=mkt_val,
                    unrealized_pnl=unrl,
                    return_pct=ret_pct,
                )
            )
        cash_r = round(ledger.cash, 2)
        total_eq = round(cash_r + total_mkt, 2)
        return AccountSummary(
            account_no=ledger.account_no,
            cash=cash_r,
            total_equity=total_eq,
            daily_start_equity=total_eq,
            daily_pnl=0.0,
            daily_pnl_pct=0.0,
            unrealized_pnl=round(total_unrl, 2),
            positions=positions,
        )

    pub_path = manager.base_dir / "public_report.json"
    if pub_path.exists():
        snap = PublishedReportSnapshot.model_validate_json(pub_path.read_text(encoding="utf-8"))
        acct = snap.account
        return AccountSummary(
            account_no="MOCK-REPORT",
            cash=acct.cash,
            total_equity=acct.total_equity,
            daily_start_equity=acct.total_equity,
            daily_pnl=0.0,
            daily_pnl_pct=acct.daily_return_pct,
            unrealized_pnl=acct.unrealized_pnl,
            positions=list(acct.positions),
        )

    init_cash = ledger.initial_cash if ledger else manager.settings.initial_paper_cash
    return AccountSummary(
        account_no="MOCK-EMPTY",
        cash=init_cash,
        total_equity=init_cash,
        daily_start_equity=init_cash,
        daily_pnl=0.0,
        daily_pnl_pct=0.0,
        unrealized_pnl=0.0,
        positions=[],
    )


async def build_terminal_summary(
    manager: MockExperimentManager,
    *,
    live: bool = False,
    show_all_logs: bool = False,
    limit: int = 10,
    color: bool = True,
) -> str:
    """Build a crisp, aligned Korean terminal summary of mock trading PnL and orders."""
    from app.experiment.manager import assert_mock_only

    assert_mock_only(manager.settings)
    st = _Styler(color)
    now = datetime.now(tz=KST)

    if not manager.config_path.exists():
        return (
            f"{st.bold('[모의투자 현황]')} 아직 실험이 초기화되지 않았습니다.\n"
            f"경로: {manager.base_dir}\n"
            "먼저 `run_experiment.py premarket` 또는 `trade`를 실행해 주세요."
        )

    config = manager.load_or_init_config(now)
    state = manager.load_state()

    ledger: HybridMockLedger | None = None
    if manager.ledger_path.exists():
        ledger = HybridMockLedger.model_validate_json(
            manager.ledger_path.read_text(encoding="utf-8")
        )

    if live:
        broker, should_close = manager._create_broker(config)
        try:
            account = await broker.get_account_summary()
        finally:
            if should_close and hasattr(broker, "aclose"):
                await broker.aclose()
        if manager.ledger_path.exists():
            ledger = HybridMockLedger.model_validate_json(
                manager.ledger_path.read_text(encoding="utf-8")
            )
    else:
        account = _load_account_offline(manager, ledger, config.execution_mode)

    day_num = manager._day_number(config, now.date().isoformat())
    mode_label = (
        "하이브리드 모의계좌 (키움 시세·로컬 체결)"
        if config.execution_mode == "hybrid_local"
        else "키움 모의서버 직접체결 (KIWOOM_ENV=mock)"
    )
    quote_mode = "실시간 시세 반영" if live else "최근 저장 기준 (--live 로 실시간 조회)"

    base_eq = state.initial_equity or (
        ledger.initial_cash if ledger is not None else config.local_initial_cash
    )
    total_equity = account.total_equity
    cash = account.cash
    invested = round(sum(p.market_value for p in account.positions), 2)
    cash_pct = (cash / total_equity * 100.0) if total_equity > 0 else 100.0
    cum_pnl = total_equity - base_eq
    cum_ret_pct = (cum_pnl / base_eq * 100.0) if base_eq > 0 else 0.0

    latest_snap = state.daily_snapshots[-1] if state.daily_snapshots else None
    daily_ret_pct = (
        account.daily_pnl_pct
        if live
        else (latest_snap.daily_return_pct if latest_snap else 0.0)
    )
    alpha_pct = latest_snap.alpha_pct if latest_snap else 0.0
    peak_eq = max(state.peak_equity, total_equity, base_eq)
    mdd_pct = ((peak_eq - total_equity) / peak_eq * 100.0) if peak_eq > 0 else 0.0

    realized_pnl = ledger.realized_pnl if ledger is not None else 0.0
    fees_paid = ledger.total_fees_paid if ledger is not None else 0.0

    sep = st.dim("=" * 78)
    sub_sep = st.dim("-" * 78)
    lines: list[str] = [
        sep,
        f"{st.bold(st.cyan(f'[{config.experiment_id}] 모의투자 매수/매도 · 수익률 현황'))}  "
        f"{st.bold(f'Day {day_num}/30')}  ({now.strftime('%Y-%m-%d %H:%M:%S KST')})",
        f"계좌: {mode_label} | 시세: {quote_mode}",
        (
            f"전략: {config.strategy.value} "
            f"(뉴스 {round(config.news_weight * 100)}% / 수급 {round(config.flow_weight * 100)}% / "
            f"매크로 {round(config.global_weight * 100)}% / "
            f"단기 {round(config.price_weight * 100)}% | "
            f"매수문턱 +{config.news_buy_threshold:.2f})"
        ),
        sep,
        st.bold("1. 계좌 · 수익률 요약"),
        (
            f"  총 평가자산 : {st.bold(f'{total_equity:>13,.0f}원')}   "
            f"(주식 {invested:,.0f}원 · 예수금 {cash:,.0f}원 [{cash_pct:.1f}%])"
        ),
        (
            f"  누적 손익   : {st.krx(cum_pnl, f'{cum_pnl:>+13,.0f}원')}   "
            f"({st.krx(cum_ret_pct, f'{cum_ret_pct:+.2f}%')} · 시작자산 {base_eq:,.0f}원)"
        ),
        (
            f"  미실현/실현 : 평가손익 "
            f"{st.krx(account.unrealized_pnl, f'{account.unrealized_pnl:+,.0f}원')} | "
            f"실현손익 {st.krx(realized_pnl, f'{realized_pnl:+,.0f}원')} | "
            f"누적 수수료/세금 {fees_paid:,.0f}원"
        ),
        (
            f"  리포트 지표 : 일간 {st.krx(daily_ret_pct, f'{daily_ret_pct:+.2f}%')} | "
            f"B&H 대비 Alpha {st.krx(alpha_pct, f'{alpha_pct:+.2f}%p')} | "
            f"MDD -{mdd_pct:.2f}%"
        ),
        sub_sep,
        st.bold(f"2. 보유 종목 현황 ({len(account.positions)}종목)"),
    ]

    if not account.positions:
        lines.append("  현재 보유 중인 종목이 없습니다 (전액 예수금 대기).")
    else:
        header = (
            "  "
            + _pad_right("종목", 18)
            + " "
            + _pad_left("수량", 6)
            + " "
            + _pad_left("매수단가", 11)
            + " "
            + _pad_left("현재가", 11)
            + " "
            + _pad_left("평가금액", 12)
            + " "
            + _pad_left("평가손익 (수익률)", 20)
        )
        lines.append(st.dim(header))
        for pos in account.positions:
            sym_lbl = f"{pos.name}({pos.symbol})"
            pnl_str = f"{pos.unrealized_pnl:+,.0f}원 ({pos.return_pct:+.2f}%)"
            row = (
                "  "
                + _pad_right(sym_lbl, 18)
                + " "
                + _pad_left(f"{pos.quantity}주", 6)
                + " "
                + _pad_left(f"{pos.avg_price:,.0f}원", 11)
                + " "
                + _pad_left(f"{pos.current_price:,.0f}원", 11)
                + " "
                + _pad_left(f"{pos.market_value:,.0f}원", 12)
                + " "
                + _pad_left(st.krx(pos.unrealized_pnl, pnl_str), 20)
            )
            lines.append(row)

    lines.extend([sub_sep, st.bold(f"3. 최근 매수/매도 체결 내역 (최대 {limit}건)")])

    seen_order_ids: set[str] = set()
    entries: list[TradeActionLog] = []
    for log in reversed(state.trade_logs):
        if not show_all_logs and log.action not in _TRADE_ACTIONS:
            continue
        if log.order_id:
            seen_order_ids.add(log.order_id)
        entries.append(log)
        if len(entries) >= limit:
            break

    if len(entries) < limit and ledger is not None:
        for ord_rec in ledger.orders:
            if ord_rec.order_id in seen_order_ids:
                continue
            action_code = "ORDER_BUY" if ord_rec.side.value == "BUY" else "ORDER_SELL"
            entries.append(
                TradeActionLog(
                    timestamp=ord_rec.created_at,
                    date=ord_rec.created_at[:10],
                    symbol=ord_rec.symbol,
                    symbol_name=ord_rec.symbol_name,
                    action=action_code,
                    quantity=ord_rec.quantity,
                    price=ord_rec.filled_price or (ord_rec.requested_price or 0.0),
                    order_id=ord_rec.order_id,
                    detail=ord_rec.message,
                )
            )
            if len(entries) >= limit:
                break

    if not entries:
        lines.append("  기록된 매수/매도 체결 내역이 없습니다 (`--all`로 관망 로그 포함 확인).")
    else:
        for item in entries:
            ts = _format_kst_time(item.timestamp)
            lbl = _ACTION_LABELS.get(item.action, item.action)
            if item.action == "ORDER_BUY":
                lbl_colored = st.krx(1.0, _pad_right(lbl, 8))
            elif item.action in {
                "ORDER_SELL",
                "STOP_LOSS",
                "TRAILING_STOP",
                "INTEL_RISK_EXIT",
                "EOD_FLATTEN",
            }:
                lbl_colored = st.krx(-1.0, _pad_right(lbl, 8))
            elif item.action == "BLOCKED":
                lbl_colored = st.yellow(_pad_right(lbl, 8))
            else:
                lbl_colored = st.dim(_pad_right(lbl, 8))

            sym_name = _pad_right(f"{item.symbol_name}({item.symbol})", 18)
            qty_txt = (
                f"{item.quantity}주 @ {item.price:,.0f}원"
                if item.quantity > 0
                else f"기준가 {item.price:,.0f}원"
            )
            notional_txt = (
                f" ({item.quantity * item.price:,.0f}원)"
                if item.quantity > 0 and item.price > 0
                else ""
            )
            oid_txt = f" [{item.order_id}]" if item.order_id else ""
            lines.append(
                f"  {st.dim(ts)}  {lbl_colored}  {sym_name}  "
                f"{qty_txt}{notional_txt}{st.dim(oid_txt)}"
            )

    lines.append(sub_sep)
    if state.post_mortems:
        last_pm = state.post_mortems[-1]
        lines.append(
            f"{st.bold('4. 최근 사후 평가')}: {last_pm.date} | {last_pm.verdict_summary}"
        )
        for lesson in state.next_day_lessons[:2]:
            lines.append(f"  • {lesson}")
    else:
        lines.append(
            f"{st.bold('4. 사후 평가 안내')}: 아직 장 마감 사후 평가 전입니다 "
            "(15:45 KST 자동 채점 후 내일 투자 반영)."
        )
    lines.append(sep)
    return "\n".join(lines)


async def build_arena_terminal_summary(
    arena_mgr: ArenaExperimentManager,
    *,
    arm_id: str | None = None,
    live: bool = False,
    show_all_logs: bool = False,
    limit: int = 10,
    color: bool = True,
) -> str:
    """Build an aligned Korean terminal summary for the 5-arm 500M arena or one arm."""
    from app.experiment.manager import assert_mock_only

    assert_mock_only(arena_mgr.settings)
    st = _Styler(color)
    now = datetime.now(tz=KST)
    today = now.date().isoformat()

    if not arena_mgr.arena_config_path.exists():
        return (
            f"{st.bold('[5전략 아레나 현황]')} 아직 아레나가 초기화되지 않았습니다.\n"
            f"경로: {arena_mgr.base_dir}\n"
            "먼저 `run_experiment.py arena-init --capital 500000000`을 실행해 주세요."
        )

    arena_cfg = arena_mgr.load_arena_config()
    if arm_id is not None:
        targets = arena_mgr._resolve_target_arms(arena_cfg, arm_id)
        arm_def = targets[0]
        shared_client = None
        should_close = False
        try:
            if live:
                shared_client, should_close = arena_mgr._open_shared_market_data()
            arm_mgr = arena_mgr._arm_manager(arm_def, shared_market_data=shared_client)
            body = await build_terminal_summary(
                arm_mgr,
                live=live,
                show_all_logs=show_all_logs,
                limit=limit,
                color=color,
            )
            banner = (
                f"{st.bold(st.cyan(f'[아레나 전략 상세: {arm_def.label} ({arm_def.arm_id})]'))}  "
                f"{arm_def.description}"
            )
            return f"{banner}\n{body}"
        finally:
            if should_close and shared_client is not None:
                await shared_client.aclose()

    arena_state = arena_mgr.load_arena_state()
    shared_client = None
    should_close = False
    try:
        frames: dict[str, pd.DataFrame] = {}
        ref_prices: dict[str, float] = {}
        if live:
            shared_client, should_close = arena_mgr._open_shared_market_data()
            frames, _, ref_prices = await arena_mgr._collect_shared_market_context(
                arena_cfg, shared_client
            )
        summary, _, _, arm_states = await arena_mgr._collect_arena_summary(
            arena_cfg,
            arena_state,
            today=today,
            ref_prices=ref_prices,
            frames=frames,
            shared_client=shared_client,
            live=live,
        )
    finally:
        if should_close and shared_client is not None:
            await shared_client.aclose()

    day_num = arena_mgr._day_number(arena_cfg, today)
    quote_mode = "실시간 시세 반영" if live else "최근 저장 기준 (--live 로 실시간 조회)"
    base_eq = summary.total_initial_capital
    cum_pnl = summary.total_equity - base_eq
    cash_pct = (
        (summary.total_cash / summary.total_equity * 100.0)
        if summary.total_equity > 0
        else 100.0
    )

    cum_ret_str = f"{summary.combined_cumulative_return_pct:+.2f}%"
    day_ret_str = f"{summary.combined_daily_return_pct:+.2f}%"
    alpha_ret_str = f"{summary.combined_alpha_pct:+.2f}%p"

    sep = st.dim("=" * 86)
    sub_sep = st.dim("-" * 86)
    lines: list[str] = [
        sep,
        (
            f"{st.bold(st.cyan(f'[{arena_cfg.arena_id}] 5전략 아레나 통합 현황'))} "
            f"({base_eq / 100_000_000:.0f}억 원 · 1억×{summary.arm_count})  "
            f"{st.bold(f'Day {day_num}/30')}  ({now.strftime('%Y-%m-%d %H:%M:%S KST')})"
        ),
        f"계좌: 하이브리드 모의원장 5계좌 (키움 실시간 시세·로컬 체결) | 시세: {quote_mode}",
        sep,
        st.bold("1. 5억 원 통합 계좌 · 수익률 요약"),
        (
            f"  총 평가자산 : {st.bold(f'{summary.total_equity:>14,.0f}원')}   "
            f"(주식 {summary.total_invested_value:,.0f}원 · "
            f"예수금 {summary.total_cash:,.0f}원 [{cash_pct:.1f}%])"
        ),
        (
            f"  누적 손익   : {st.krx(cum_pnl, f'{cum_pnl:>+14,.0f}원')}   "
            f"({st.krx(summary.combined_cumulative_return_pct, cum_ret_str)} "
            f"· 시작자산 {base_eq:,.0f}원)"
        ),
        (
            f"  미실현/실현 : 평가손익 "
            f"{st.krx(summary.total_unrealized_pnl, f'{summary.total_unrealized_pnl:+,.0f}원')} | "
            f"실현손익 "
            f"{st.krx(summary.total_realized_pnl, f'{summary.total_realized_pnl:+,.0f}원')} | "
            f"누적 수수료/세금 {summary.total_fees_paid:,.0f}원"
        ),
        (
            f"  리포트 지표 : 일간 "
            f"{st.krx(summary.combined_daily_return_pct, day_ret_str)} | "
            f"B&H 대비 Alpha "
            f"{st.krx(summary.combined_alpha_pct, alpha_ret_str)} | "
            f"MDD -{summary.combined_mdd_pct:.2f}%"
        ),
        sub_sep,
        st.bold("2. 5전략 아레나 리더보드"),
    ]

    lb_header = (
        "  "
        + _pad_right("순위", 4)
        + " "
        + _pad_right("전략", 18)
        + " "
        + _pad_left("평가자산", 14)
        + " "
        + _pad_left("누적", 8)
        + " "
        + _pad_left("일간", 8)
        + " "
        + _pad_left("Alpha", 9)
        + " "
        + _pad_left("현금%", 7)
        + " "
        + _pad_left("보유", 5)
        + " "
        + _pad_left("등급", 4)
    )
    lines.append(st.dim(lb_header))
    for arm in summary.leaderboard:
        arm_cash_pct = (arm.cash / arm.total_equity * 100.0) if arm.total_equity > 0 else 100.0
        grade_str = arm.post_mortem_grade or "-"
        alpha_str = f"{arm.alpha_pct:+.2f}%p"
        cum_str = f"{arm.cumulative_return_pct:+.2f}%"
        day_str = f"{arm.daily_return_pct:+.2f}%"
        row = (
            "  "
            + _pad_right(f"#{arm.rank}", 4)
            + " "
            + _pad_right(arm.label, 18)
            + " "
            + _pad_left(f"{arm.total_equity:,.0f}원", 14)
            + " "
            + _pad_left(st.krx(arm.cumulative_return_pct, cum_str), 8)
            + " "
            + _pad_left(st.krx(arm.daily_return_pct, day_str), 8)
            + " "
            + _pad_left(st.krx(arm.alpha_pct, alpha_str), 9)
            + " "
            + _pad_left(f"{arm_cash_pct:.1f}%", 7)
            + " "
            + _pad_left(f"{arm.open_positions_count}개", 5)
            + " "
            + _pad_left(grade_str, 4)
        )
        lines.append(row)

    lines.extend([sub_sep, st.bold("3. 전략별 보유 종목 현황")])
    any_pos = any(arm.positions for arm in summary.leaderboard)
    if not any_pos:
        lines.append("  전 전략 예수금 100% 대기 중 (보유 종목 없음).")
    else:
        pos_header = (
            "  "
            + _pad_right("전략", 16)
            + " "
            + _pad_right("종목", 16)
            + " "
            + _pad_left("수량", 6)
            + " "
            + _pad_left("매수단가", 11)
            + " "
            + _pad_left("현재가", 11)
            + " "
            + _pad_left("평가손익 (수익률)", 19)
        )
        lines.append(st.dim(pos_header))
        for arm in summary.leaderboard:
            for pos in arm.positions:
                pnl_str = f"{pos.unrealized_pnl:+,.0f}원 ({pos.return_pct:+.2f}%)"
                lines.append(
                    "  "
                    + _pad_right(arm.label, 16)
                    + " "
                    + _pad_right(f"{pos.name}({pos.symbol})", 16)
                    + " "
                    + _pad_left(f"{pos.quantity}주", 6)
                    + " "
                    + _pad_left(f"{pos.avg_price:,.0f}원", 11)
                    + " "
                    + _pad_left(f"{pos.current_price:,.0f}원", 11)
                    + " "
                    + _pad_left(st.krx(pos.unrealized_pnl, pnl_str), 19)
                )

    lines.extend([sub_sep, st.bold(f"4. 최근 매수/매도 체결 내역 (최대 {limit}건)")])
    label_map = {a.arm_id: a.label for a in arena_cfg.arms}
    tagged_entries: list[tuple[str, TradeActionLog]] = []
    for a_id, arm_st in arm_states.items():
        arm_lbl = label_map.get(a_id, a_id)
        for log in arm_st.trade_logs:
            if not show_all_logs and log.action not in _TRADE_ACTIONS:
                continue
            tagged_entries.append((arm_lbl, log))
    tagged_entries.sort(key=lambda pair: pair[1].timestamp, reverse=True)
    tagged_entries = tagged_entries[:limit]

    if not tagged_entries:
        lines.append("  기록된 매수/매도 체결 내역이 없습니다 (`--all`로 관망 로그 포함 확인).")
    else:
        for arm_lbl, item in tagged_entries:
            ts = _format_kst_time(item.timestamp)
            lbl = _ACTION_LABELS.get(item.action, item.action)
            if item.action == "ORDER_BUY":
                lbl_colored = st.krx(1.0, _pad_right(lbl, 8))
            elif item.action in {
                "ORDER_SELL",
                "STOP_LOSS",
                "TRAILING_STOP",
                "INTEL_RISK_EXIT",
                "EOD_FLATTEN",
            }:
                lbl_colored = st.krx(-1.0, _pad_right(lbl, 8))
            elif item.action == "BLOCKED":
                lbl_colored = st.yellow(_pad_right(lbl, 8))
            else:
                lbl_colored = st.dim(_pad_right(lbl, 8))
            arm_col = _pad_right(f"[{arm_lbl}]", 18)
            sym_col = _pad_right(f"{item.symbol_name}({item.symbol})", 17)
            qty_txt = (
                f"{item.quantity}주 @ {item.price:,.0f}원"
                if item.quantity > 0
                else f"기준가 {item.price:,.0f}원"
            )
            lines.append(
                f"  {st.dim(ts)}  {arm_col}  {lbl_colored}  {sym_col}  {qty_txt}"
            )

    arm_ids_txt = "|".join(a.arm_id for a in arena_cfg.arms)
    lines.extend(
        [
            sub_sep,
            f"개별 전략 상세 조회: ./trade-status --arm <{arm_ids_txt}>",
            sep,
        ]
    )
    return "\n".join(lines)
