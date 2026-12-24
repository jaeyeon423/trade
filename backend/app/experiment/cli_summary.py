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
    ExperimentState,
    PreMarketStrategyPlan,
    PublishedReportSnapshot,
    TradeActionLog,
)
from app.models.schemas import AccountSummary, Position

if TYPE_CHECKING:
    from app.experiment.arena import ArenaExperimentManager
    from app.experiment.manager import MockExperimentManager

KST = ZoneInfo("Asia/Seoul")
_WIDTH = 74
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

_COMPACT_ACTION_BADGES: dict[str, str] = {
    "ORDER_BUY": "[매수]",
    "ORDER_SELL": "[매도]",
    "STOP_LOSS": "[손절]",
    "TRAILING_STOP": "[손절]",
    "INTEL_RISK_EXIT": "[청산]",
    "EOD_FLATTEN": "[청산]",
    "EOD_FLAT_SKIP": "[생략]",
    "CHASE_BLOCKED": "[추격]",
    "BLOCKED": "[거부]",
    "HOLD": "[관망]",
    "SKIP_SELL": "[보류]",
    "SKIP_IDEMPOTENT": "[중복]",
    "SKIP_ALREADY_HELD": "[보유]",
    "INTEL_BLOCKED": "[차단]",
    "REGIME_BLOCKED": "[장세]",
}

_SELL_ACTIONS = {
    "ORDER_SELL",
    "STOP_LOSS",
    "TRAILING_STOP",
    "INTEL_RISK_EXIT",
    "EOD_FLATTEN",
}


def _display_width(text: str) -> int:
    clean = _ANSI_RE.sub("", text)
    return sum(2 if unicodedata.east_asian_width(ch) in {"F", "W"} else 1 for ch in clean)


def _pad_right(text: str, width: int) -> str:
    return text + (" " * max(0, width - _display_width(text)))


def _pad_left(text: str, width: int) -> str:
    return (" " * max(0, width - _display_width(text))) + text


def _wrap_width(text: str, max_width: int) -> list[str]:
    if _display_width(text) <= max_width:
        return [text]
    lines: list[str] = []
    cur_chars: list[str] = []
    cur_w = 0
    for ch in text:
        w = 2 if unicodedata.east_asian_width(ch) in {"F", "W"} else 1
        if cur_w + w > max_width and cur_chars:
            lines.append("".join(cur_chars).rstrip())
            cur_chars = [] if ch == " " else [ch]
            cur_w = 0 if ch == " " else w
        else:
            cur_chars.append(ch)
            cur_w += w
    if cur_chars:
        lines.append("".join(cur_chars).rstrip())
    return lines or [""]


def _truncate_width(text: str, max_width: int) -> str:
    if _display_width(text) <= max_width:
        return text
    out: list[str] = []
    cur = 0
    limit = max(0, max_width - 1)
    for ch in text:
        w = 2 if unicodedata.east_asian_width(ch) in {"F", "W"} else 1
        if cur + w > limit:
            break
        out.append(ch)
        cur += w
    return "".join(out) + "…"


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
            return self.wrap(text, "91")  # KRX up: bright red
        if value < 0:
            return self.wrap(text, "94")  # KRX down: bright blue (readable on dark bg)
        return text

    def krx_bold(self, value: float, text: str) -> str:
        if value > 0:
            return self.wrap(text, "1;91")
        if value < 0:
            return self.wrap(text, "1;94")
        return self.bold(text)


def _section_header(title: str, st: _Styler, width: int = _WIDTH) -> str:
    prefix_w = 3 + _display_width(title) + 1  # "── " + title + " "
    rem = max(2, width - prefix_w)
    return f"{st.dim('── ')}{st.bold(title)}{st.dim(' ' + '─' * rem)}"


def _format_krw_short(amount: float) -> str:
    abs_val = abs(amount)
    sign = "-" if amount < 0 else ""
    if abs_val >= 100_000_000:
        return f"{sign}{abs_val / 100_000_000:.2f}억"
    if abs_val >= 10_000:
        return f"{sign}{abs_val / 10_000:,.0f}만"
    return f"{amount:,.0f}원"


def _format_ratio_bar(invested_ratio: float, st: _Styler, width: int = 18) -> str:
    clamped = min(1.0, max(0.0, invested_ratio))
    filled = round(clamped * width)
    empty = width - filled
    bar = st.cyan("█" * filled) + st.dim("░" * empty)
    return f"[{bar}]"


def _format_mmdd(date_str: str) -> str:
    if len(date_str) >= 10 and date_str[4] == "-" and date_str[7] == "-":
        return f"{date_str[5:7]}/{date_str[8:10]}"
    return date_str


def _format_kst_time(iso_str: str) -> str:
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00")).astimezone(KST)
        return dt.strftime("%m-%d %H:%M")
    except ValueError:
        return iso_str[:16]


def _format_name_list(names: list[str], *, max_items: int = 3) -> str:
    if not names:
        return "없음"
    if len(names) <= max_items:
        return ", ".join(names)
    return f"{', '.join(names[:max_items])} 외 {len(names) - max_items}"


def _build_premarket_lines(plan: PreMarketStrategyPlan | None, st: _Styler) -> list[str]:
    if plan is None:
        return []
    mmdd = _format_mmdd(plan.date)
    buy_names = [s.name for s in plan.buy_candidates]
    avoid_names = [s.name for s in plan.avoid_or_sell_list]
    header = f"  {st.bold(f'전략 브리핑 ({mmdd} 장전)')}  {st.cyan(plan.stance_label)}"
    detail = (
        f"  매수후보: {_format_name_list(buy_names, max_items=3)}  |  "
        f"주의: {_format_name_list(avoid_names, max_items=2)}"
    )
    return [header, _truncate_width(detail, _WIDTH)]


def _color_action_badge(action: str, label: str, st: _Styler, width: int) -> str:
    padded = _pad_right(label, width)
    if action == "ORDER_BUY":
        return st.krx(1.0, padded)
    if action in _SELL_ACTIONS:
        return st.krx(-1.0, padded)
    if action in {"BLOCKED", "CHASE_BLOCKED"}:
        return st.yellow(padded)
    return st.dim(padded)


def _format_header_line(left: str, right: str, width: int = _WIDTH) -> str:
    gap = max(2, width - _display_width(left) - _display_width(right))
    return f"{left}{' ' * gap}{right}"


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
    today = now.date().isoformat()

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

    day_num = manager._day_number(config, today)
    quote_mode = "실시간 시세 반영" if live else "저장 기준 (--live 실시간)"

    base_eq = state.initial_equity or (
        ledger.initial_cash if ledger is not None else config.local_initial_cash
    )
    total_equity = account.total_equity
    cash = account.cash
    invested = round(sum(p.market_value for p in account.positions), 2)
    cash_pct = (cash / total_equity * 100.0) if total_equity > 0 else 100.0
    inv_pct = max(0.0, 100.0 - cash_pct)
    cum_pnl = total_equity - base_eq
    cum_ret_pct = (cum_pnl / base_eq * 100.0) if base_eq > 0 else 0.0

    latest_snap = state.daily_snapshots[-1] if state.daily_snapshots else None
    if live:
        daily_label = "오늘 손익"
        daily_ret_pct = account.daily_pnl_pct
        daily_pnl_krw = account.daily_pnl
    elif latest_snap is not None:
        daily_label = f"{_format_mmdd(latest_snap.date)} 마감"
        daily_ret_pct = latest_snap.daily_return_pct
        prev_eq = (
            state.daily_snapshots[-2].total_equity
            if len(state.daily_snapshots) >= 2
            else base_eq
        )
        daily_pnl_krw = latest_snap.total_equity - prev_eq
    else:
        daily_label = "일간 손익"
        daily_ret_pct = 0.0
        daily_pnl_krw = 0.0

    alpha_pct = latest_snap.alpha_pct if latest_snap else 0.0
    peak_eq = max(state.peak_equity, total_equity, base_eq)
    mdd_pct = ((peak_eq - total_equity) / peak_eq * 100.0) if peak_eq > 0 else 0.0

    realized_pnl = ledger.realized_pnl if ledger is not None else 0.0
    fees_paid = ledger.total_fees_paid if ledger is not None else 0.0

    from app.experiment.arena import _summarize_arm_params

    heavy_sep = st.dim("━" * _WIDTH)
    title_left = f"  {st.bold(st.cyan(f'[{config.experiment_id}] 모의투자 현황'))}"
    title_right = f"{st.bold(f'Day {day_num}/30')} · {now.strftime('%m-%d %H:%M')}  "
    params_lines = _wrap_width(_summarize_arm_params(config), _WIDTH - 8)

    bar_str = _format_ratio_bar(inv_pct / 100.0, st)
    lines: list[str] = [
        heavy_sep,
        _format_header_line(title_left, title_right),
        f"  {st.dim(f'시세: {quote_mode}  |  전략: {config.strategy.value}')}",
        f"  {st.dim(f'설정: {params_lines[0]}')}",
        *[f"  {st.dim(f'      {extra}')}" for extra in params_lines[1:]],
        heavy_sep,
        "",
        (
            f"  {_pad_right('총 평가자산', 12)}  "
            f"{st.bold(_pad_left(f'{total_equity:,.0f}원', 13))}   "
            f"{st.dim(f'원금 {base_eq:,.0f}원')}"
        ),
        (
            f"  {_pad_right('누적 손익', 12)}  "
            f"{st.krx_bold(cum_pnl, _pad_left(f'{cum_pnl:+,.0f}원', 13))}   "
            f"({st.krx_bold(cum_ret_pct, f'{cum_ret_pct:+.2f}%')})"
        ),
        (
            f"  {_pad_right(daily_label, 12)}  "
            f"{st.krx(daily_pnl_krw, _pad_left(f'{daily_pnl_krw:+,.0f}원', 13))}   "
            f"({st.krx(daily_ret_pct, f'{daily_ret_pct:+.2f}%')})"
        ),
        (
            f"  {_pad_right('평가 / 실현', 12)}  "
            f"{st.krx(account.unrealized_pnl, f'{account.unrealized_pnl:+,.0f}원')} / "
            f"{st.krx(realized_pnl, f'{realized_pnl:+,.0f}원')}  "
            f"{st.dim(f'(수수료 {fees_paid:,.0f}원)')}"
        ),
        (
            f"  {_pad_right('시장 대비', 12)}  "
            f"Alpha {st.krx(alpha_pct, f'{alpha_pct:+.2f}%p')} · "
            f"최대낙폭(MDD) -{mdd_pct:.2f}%"
        ),
        "",
        (
            f"  투자 비중  {bar_str}  "
            f"주식 {inv_pct:.1f}% ({_format_krw_short(invested)}) · "
            f"현금 {cash_pct:.1f}% ({_format_krw_short(cash)})"
        ),
        "",
        _section_header(f"보유 종목 ({len(account.positions)}종목)", st),
    ]

    if not account.positions:
        lines.append(f"  {st.dim('보유 중인 종목이 없습니다 (전액 현금 대기).')}")
    else:
        sorted_pos = sorted(account.positions, key=lambda p: -p.unrealized_pnl)
        for idx, pos in enumerate(sorted_pos):
            branch = "└─" if idx == len(sorted_pos) - 1 else "├─"
            sym_lbl = _pad_right(f"{pos.name}({pos.symbol})", 17)
            qty_col = _pad_left(f"{pos.quantity}주", 5)
            px_flow = (
                f"{_pad_left(f'{pos.avg_price:,.0f}', 8)}->"
                f"{_pad_left(f'{pos.current_price:,.0f}원', 10)}"
            )
            pnl_str = f"{pos.unrealized_pnl:+,.0f}원 ({pos.return_pct:+.2f}%)"
            lines.append(
                f"  {st.dim(branch)} {sym_lbl} {qty_col}  {px_flow}  "
                f"{st.krx(pos.unrealized_pnl, _pad_left(pnl_str, 19))}"
            )

    lines.extend(["", _section_header(f"최근 체결 내역 (최대 {limit}건)", st)])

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
        lines.append(f"  {st.dim('기록된 체결 내역이 없습니다 (`--all`로 관망 로그 포함 확인).')}")
    else:
        for item in entries:
            ts = _format_kst_time(item.timestamp)
            lbl = _ACTION_LABELS.get(item.action, item.action)
            lbl_colored = _color_action_badge(item.action, lbl, st, 8)
            sym_name = _pad_right(f"{item.symbol_name}({item.symbol})", 17)
            qty_txt = (
                f"{_pad_left(f'{item.quantity}주', 6)}  {_pad_left(f'{item.price:,.0f}원', 11)}"
                if item.quantity > 0
                else f"기준가 {_pad_left(f'{item.price:,.0f}원', 11)}"
            )
            notional_txt = (
                f" ({_format_krw_short(item.quantity * item.price)})"
                if item.quantity > 0 and item.price > 0
                else ""
            )
            lines.append(
                f"  {st.dim(ts)}  {lbl_colored}  {sym_name}  {qty_txt}{st.dim(notional_txt)}"
            )

    lines.append("")
    if state.post_mortems:
        last_pm = state.post_mortems[-1]
        lines.append(_section_header(f"최근 사후 평가 ({_format_mmdd(last_pm.date)})", st))
        lines.append(f"  {last_pm.verdict_summary}")
        for lesson in state.next_day_lessons[:2]:
            wrapped = _wrap_width(lesson, _WIDTH - 4)
            lines.append(f"  {st.dim('•')} {wrapped[0]}")
            for cont in wrapped[1:]:
                lines.append(f"    {cont}")
    else:
        lines.append(_section_header("사후 평가 안내", st))
        lines.append(f"  {st.dim('아직 장 마감 사후 평가 전입니다 (15:45 KST 자동 채점).')}")
    lines.append(heavy_sep)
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
    """Build a clean, 74-column Korean terminal dashboard for the 5-arm arena or one arm."""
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
                f"{st.bold(st.cyan(f'[아레나 전략 상세: {arm_def.label} ({arm_def.arm_id})]'))}\n"
                f"  {st.dim(arm_def.description)}"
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
    base_eq = summary.total_initial_capital
    cum_pnl = summary.total_equity - base_eq
    cash_pct = (
        (summary.total_cash / summary.total_equity * 100.0)
        if summary.total_equity > 0
        else 100.0
    )
    inv_pct = max(0.0, 100.0 - cash_pct)

    # When offline before today's close/trade, display the most recent closed trading day's
    # daily return and grade instead of a misleading "+0.00% / -".
    has_today_snap = any(s.date == today for s in arena_state.daily_snapshots)
    total_trades_today = sum(a.trades_today for a in summary.leaderboard)
    use_last_closed = (
        (not live)
        and (not has_today_snap)
        and total_trades_today == 0
        and bool(arena_state.daily_snapshots)
    )

    ref_date: str | None = None
    if use_last_closed:
        last_snap = arena_state.daily_snapshots[-1]
        ref_date = last_snap.date
        ref_mmdd = _format_mmdd(ref_date)
        prev_eq = (
            arena_state.daily_snapshots[-2].total_equity
            if len(arena_state.daily_snapshots) >= 2
            else (arena_state.initial_equity or base_eq)
        )
        day_pnl_krw = last_snap.total_equity - prev_eq
        day_ret_pct = last_snap.daily_return_pct
        day_row_label = f"{ref_mmdd} 마감"
        day_col_header = ref_mmdd
        quote_subtitle = f"저장 기준 ({ref_mmdd} 마감 · 실시간 시세는 --live)"
    else:
        prior_snaps = [s for s in arena_state.daily_snapshots if s.date < today]
        prev_eq = (
            prior_snaps[-1].total_equity
            if prior_snaps
            else (arena_state.initial_equity or base_eq)
        )
        day_pnl_krw = summary.total_equity - prev_eq
        day_ret_pct = summary.combined_daily_return_pct
        if live:
            day_row_label = "오늘 손익"
            day_col_header = "오늘"
            quote_subtitle = "실시간 시세 반영 (키움 모의시세 · 로컬 체결)"
        else:
            day_row_label = f"{_format_mmdd(today)} 마감"
            day_col_header = "오늘"
            quote_subtitle = "저장 기준 (실시간 시세는 --live)"

    cum_ret_str = f"{summary.combined_cumulative_return_pct:+.2f}%"
    day_ret_str = f"{day_ret_pct:+.2f}%"
    alpha_ret_str = f"{summary.combined_alpha_pct:+.2f}%p"

    # Representative premarket plan (prefer adaptive_news, fallback to first available)
    rep_state: ExperimentState | None = arm_states.get("adaptive_news")
    if rep_state is None or rep_state.latest_premarket_plan is None:
        rep_state = next(
            (s for s in arm_states.values() if s.latest_premarket_plan is not None),
            None,
        )
    premarket_plan = rep_state.latest_premarket_plan if rep_state is not None else None

    heavy_sep = st.dim("━" * _WIDTH)
    title_left = (
        f"  {st.bold(st.cyan('5전략 아레나 통합 현황'))} "
        f"{st.dim(f'({base_eq / 100_000_000:.0f}억 · 1억×{summary.arm_count})')}"
    )
    title_right = f"{st.bold(f'Day {day_num}/30')} · {now.strftime('%m-%d %H:%M')}  "
    bar_str = _format_ratio_bar(inv_pct / 100.0, st)

    lines: list[str] = [
        heavy_sep,
        _format_header_line(title_left, title_right),
        f"  {st.dim(quote_subtitle)}",
        heavy_sep,
        "",
        (
            f"  {_pad_right('총 평가자산', 12)}  "
            f"{st.bold(_pad_left(f'{summary.total_equity:,.0f}원', 13))}   "
            f"{st.dim(f'원금 {base_eq:,.0f}원')}"
        ),
        (
            f"  {_pad_right('누적 손익', 12)}  "
            f"{st.krx_bold(cum_pnl, _pad_left(f'{cum_pnl:+,.0f}원', 13))}   "
            f"({st.krx_bold(summary.combined_cumulative_return_pct, cum_ret_str)})"
        ),
        (
            f"  {_pad_right(day_row_label, 12)}  "
            f"{st.krx(day_pnl_krw, _pad_left(f'{day_pnl_krw:+,.0f}원', 13))}   "
            f"({st.krx(day_ret_pct, day_ret_str)})"
        ),
        (
            f"  {_pad_right('평가 / 실현', 12)}  "
            f"{st.krx(summary.total_unrealized_pnl, f'{summary.total_unrealized_pnl:+,.0f}원')} / "
            f"{st.krx(summary.total_realized_pnl, f'{summary.total_realized_pnl:+,.0f}원')}  "
            f"{st.dim(f'(수수료 {summary.total_fees_paid:,.0f}원)')}"
        ),
        (
            f"  {_pad_right('시장 대비', 12)}  "
            f"Alpha {st.krx(summary.combined_alpha_pct, alpha_ret_str)} · "
            f"최대낙폭(MDD) -{summary.combined_mdd_pct:.2f}%"
        ),
        "",
        (
            f"  투자 비중  {bar_str}  "
            f"주식 {inv_pct:.1f}% ({_format_krw_short(summary.total_invested_value)}) · "
            f"현금 {cash_pct:.1f}% ({_format_krw_short(summary.total_cash)})"
        ),
    ]

    brief_lines = _build_premarket_lines(premarket_plan, st)
    if brief_lines:
        lines.append("")
        lines.extend(brief_lines)

    lines.extend(["", _section_header("5전략 순위 (각 1억 원)", st)])
    lb_header = (
        "  "
        + _pad_right("순위", 4)
        + " "
        + _pad_right("전략", 17)
        + " "
        + _pad_left("원금대비 손익", 13)
        + " "
        + _pad_left("누적", 8)
        + " "
        + _pad_left(day_col_header, 8)
        + " "
        + _pad_left("보유", 5)
        + " "
        + _pad_left("현금", 5)
        + " "
        + _pad_left("등급", 4)
    )
    lines.append(st.dim(lb_header))

    for arm in summary.leaderboard:
        arm_st = arm_states.get(arm.arm_id)
        arm_pnl = arm.total_equity - arm.initial_capital
        arm_cash_pct = (arm.cash / arm.total_equity * 100.0) if arm.total_equity > 0 else 100.0

        arm_day_ret = arm.daily_return_pct
        if use_last_closed and ref_date is not None and arm_st is not None:
            matched_snap = next(
                (s for s in reversed(arm_st.daily_snapshots) if s.date == ref_date),
                None,
            )
            if matched_snap is not None:
                arm_day_ret = matched_snap.daily_return_pct

        grade_str = arm.post_mortem_grade
        if not grade_str and arm_st is not None and arm_st.post_mortems:
            grade_str = arm_st.post_mortems[-1].overall_grade
        grade_str = grade_str or "-"

        pnl_txt = f"{arm_pnl:+,.0f}원"
        cum_txt = f"{arm.cumulative_return_pct:+.2f}%"
        day_txt = f"{arm_day_ret:+.2f}%"
        row = (
            "  "
            + _pad_right(f"#{arm.rank}", 4)
            + " "
            + _pad_right(arm.label, 17)
            + " "
            + _pad_left(st.krx(arm_pnl, pnl_txt), 13)
            + " "
            + _pad_left(st.krx(arm.cumulative_return_pct, cum_txt), 8)
            + " "
            + _pad_left(st.krx(arm_day_ret, day_txt), 8)
            + " "
            + _pad_left(f"{arm.open_positions_count}개", 5)
            + " "
            + _pad_left(f"{arm_cash_pct:.0f}%", 5)
            + " "
            + _pad_left(grade_str, 4)
        )
        lines.append(row)

    total_pos_count = sum(len(arm.positions) for arm in summary.leaderboard)
    pos_title = (
        f"보유 종목 (총 {total_pos_count}건 · 평가 {summary.total_unrealized_pnl:+,.0f}원)"
        if total_pos_count > 0
        else "보유 종목"
    )
    lines.extend(["", _section_header(pos_title, st)])

    if total_pos_count == 0:
        lines.append(f"  {st.dim('전 전략 현금 100% 대기 중 (보유 종목 없음).')}")
    else:
        arms_with_pos = sorted(
            (arm for arm in summary.leaderboard if arm.positions),
            key=lambda a: -a.unrealized_pnl,
        )
        cash_only_arms = [arm.label for arm in summary.leaderboard if not arm.positions]
        for arm in arms_with_pos:
            arm_unrl = st.krx(arm.unrealized_pnl, f"{arm.unrealized_pnl:+,.0f}원")
            lines.append(
                f"  {st.bold(arm.label)} "
                f"{st.dim(f'({len(arm.positions)}종목 ·')} {arm_unrl}{st.dim(')')}"
            )
            sorted_pos = sorted(arm.positions, key=lambda p: -p.unrealized_pnl)
            for idx, pos in enumerate(sorted_pos):
                branch = "└─" if idx == len(sorted_pos) - 1 else "├─"
                name_col = _pad_right(pos.name, 10)
                qty_col = _pad_left(f"{pos.quantity}주", 5)
                px_flow = (
                    f"{_pad_left(f'{pos.avg_price:,.0f}', 9)} -> "
                    f"{_pad_left(f'{pos.current_price:,.0f}원', 11)}"
                )
                pnl_str = f"{pos.unrealized_pnl:+,.0f}원 ({pos.return_pct:+.2f}%)"
                lines.append(
                    f"    {st.dim(branch)} {name_col} {qty_col}  {px_flow}  "
                    f"{st.krx(pos.unrealized_pnl, _pad_left(pnl_str, 19))}"
                )
        if cash_only_arms:
            cash_note = f"※ 보유 없음 (전액 현금): {', '.join(cash_only_arms)}"
            wrapped_note = _wrap_width(cash_note, _WIDTH - 2)
            lines.append(f"  {st.dim(wrapped_note[0])}")
            for cont in wrapped_note[1:]:
                lines.append(f"    {st.dim(cont)}")

    lines.extend(["", _section_header(f"최근 체결 (최근 {limit}건 · 더보기는 -n 10)", st)])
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
        lines.append(f"  {st.dim('기록된 체결 내역이 없습니다 (`--all`로 관망 로그 포함 확인).')}")
    else:
        for arm_lbl, item in tagged_entries:
            ts = _format_kst_time(item.timestamp)
            badge = _COMPACT_ACTION_BADGES.get(item.action, f"[{item.action[:4]}]")
            badge_col = _color_action_badge(item.action, badge, st, 6)
            sym_col = _pad_right(item.symbol_name, 10)
            qty_col = (
                f"{_pad_left(f'{item.quantity}주', 5)} {_pad_left(f'{item.price:,.0f}원', 11)}"
                if item.quantity > 0
                else f"기준 {_pad_left(f'{item.price:,.0f}원', 11)}"
            )
            lines.append(
                f"  {st.dim(ts)}  {badge_col}  {sym_col} {qty_col}  {st.dim(arm_lbl)}"
            )

    arm_ids = [a.arm_id for a in arena_cfg.arms]
    first_ids = ", ".join(arm_ids[:3])
    rest_ids = ", ".join(arm_ids[3:])
    wrap_ids = bool(rest_ids) and (len(first_ids) + len(rest_ids) >= 58)
    ids_line1 = f"{first_ids}," if wrap_ids else (", ".join(arm_ids))
    lines.extend(
        [
            "",
            heavy_sep,
            f"  {st.dim('실시간: ./trade-status --live  |  자동갱신: ./trade-status -w 30')}",
            f"  {st.dim('상세  : ./trade-status --arm <전략명>  |  전체로그: --all')}",
            f"  {st.dim(f'전략명: {ids_line1}')}",
        ]
    )
    if wrap_ids:
        lines.append(f"  {st.dim(f'        {rest_ids}')}")
    return "\n".join(lines)
