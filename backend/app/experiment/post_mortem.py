"""Daily EOD post-mortem evaluator, root-cause diagnostics, and next-day parameter calibration."""

from __future__ import annotations

import re
from typing import Any, Literal

import pandas as pd

from app.experiment.models import (
    KOSPI8_NAME_MAP,
    DailyPostMortem,
    ExperimentConfig,
    FactorDiagnostic,
    PreMarketStockPlan,
    PreMarketStrategyPlan,
    StockPostMortem,
    SymbolEvaluationSummary,
    TradeActionLog,
)
from app.market_intel.models import GlobalIntelSnapshot, InvestorFlow
from app.models.schemas import StrategyName

_FACTOR_BOUNDS: dict[str, tuple[float, float]] = {
    "news": (0.20, 0.55),
    "flow": (0.10, 0.40),
    "global": (0.10, 0.35),
    "price": (0.08, 0.30),
}

_FACTOR_LABELS: dict[str, str] = {
    "news": "종목 뉴스",
    "flow": "외국인·기관 수급",
    "global": "글로벌 매크로",
    "price": "단기 20일 추세",
}

_FACTOR_CONFIG_KEYS: dict[str, str] = {
    "news": "news_weight",
    "flow": "flow_weight",
    "global": "global_weight",
    "price": "price_weight",
}

_PRIORITY_ACTIONS = {
    "STOP_LOSS",
    "TRAILING_STOP",
    "INTEL_RISK_EXIT",
    "ORDER_SELL",
    "ORDER_BUY",
    "BLOCKED",
}

_MACRO_RE = re.compile(r"매크로\s*([+-]?\d+(?:\.\d+)?)")
_PRICE_RE = re.compile(r"단기20일\s*([+-]?\d+(?:\.\d+)?)")


def _clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, value))


def _extract_legacy_factor_scores(rationale: str) -> tuple[float | None, float | None]:
    """Parse macro and short-term price scores from historical Korean rationale strings."""
    macro_match = _MACRO_RE.search(rationale)
    price_match = _PRICE_RE.search(rationale)
    macro_val = float(macro_match.group(1)) if macro_match else None
    price_val = float(price_match.group(1)) if price_match else None
    return macro_val, price_val


def _select_executed_action(logs: list[TradeActionLog]) -> tuple[str, float | None]:
    if not logs:
        return "HOLD", None
    buy_log = next((item for item in logs if item.action == "ORDER_BUY" and item.price > 0), None)
    entry_price = buy_log.price if buy_log is not None else None

    for item in reversed(logs):
        if item.action in _PRIORITY_ACTIONS:
            return item.action, entry_price
    return logs[-1].action, entry_price


def _classify_stock_verdict(
    planned_category: Literal["BUY_CANDIDATE", "WATCH", "AVOID_OR_SELL"],
    executed_action: str,
    intraday_return_pct: float,
) -> tuple[Literal["HIT", "PARTIAL", "MISS_LOSS", "MISS_OPPORTUNITY", "NEUTRAL"], str]:
    if planned_category == "BUY_CANDIDATE" or executed_action == "ORDER_BUY":
        if intraday_return_pct >= 0.5:
            return "HIT", "예측 적중"
        if intraday_return_pct >= -0.5:
            return "PARTIAL", "보합/소폭 등락"
        return "MISS_LOSS", "오판 (매수 후 하락)"

    if planned_category == "AVOID_OR_SELL":
        if intraday_return_pct <= 0.5:
            return "HIT", "회피 적중"
        if intraday_return_pct <= 1.8:
            return "PARTIAL", "부분 적중 (소폭 반등)"
        return "MISS_OPPORTUNITY", "기회손실 (보류 종목 급등)"

    if intraday_return_pct >= 2.0:
        return "MISS_OPPORTUNITY", "기회손실 (관망 종목 급등)"
    if intraday_return_pct <= -2.0:
        return "HIT", "관망 방어 적중"
    return "NEUTRAL", "중립 관망 적중"


def _diagnose_stock_mismatch(
    *,
    planned_category: Literal["BUY_CANDIDATE", "WATCH", "AVOID_OR_SELL"],
    verdict: Literal["HIT", "PARTIAL", "MISS_LOSS", "MISS_OPPORTUNITY", "NEUTRAL"],
    intraday_return_pct: float,
    expected_composite: float,
    buy_threshold: float,
    news_score: float,
    morning_flow: float | None,
    eod_flow: InvestorFlow | None,
    global_score: float,
    price_score: float,
    intel_eod: GlobalIntelSnapshot,
) -> str:
    if verdict == "MISS_LOSS":
        if (
            eod_flow is not None
            and morning_flow is not None
            and eod_flow.flow_score < morning_flow - 0.30
        ):
            return (
                f"장중 수급 이탈 — 장전 수급({morning_flow:+.2f}) 대비 "
                f"마감 수급({eod_flow.flow_score:+.2f})이 급격히 약화"
            )
        if news_score >= 0.15:
            return (
                f"호재 뉴스 선반영(차익실현) — 장전 뉴스({news_score:+.2f}) 대비 "
                f"장중 매수세 지속 실패({intraday_return_pct:+.2f}%)"
            )
        if global_score < 0 or intel_eod.regime in {"CAUTION", "RISK_OFF"}:
            return (
                f"글로벌 매크로 역풍({intel_eod.regime}) — "
                f"대외 경계감으로 상승 탄력 둔화({intraday_return_pct:+.2f}%)"
            )
        if price_score > 0.25:
            return (
                f"단기 과열 부담 — 20일 단기 점수({price_score:+.2f}) 과열 이후 "
                f"차익 매물 출회({intraday_return_pct:+.2f}%)"
            )
        return (
            f"장중 모멘텀 둔화 — 기대 점수({expected_composite:+.2f}) 대비 "
            f"실제 매수세 유입 부족({intraday_return_pct:+.2f}%)"
        )

    if verdict == "MISS_OPPORTUNITY":
        if morning_flow is not None and morning_flow <= -0.35:
            return (
                f"후행 3일 수급 왜곡 — 직전 순매도({morning_flow:+.2f}) 과대 반영으로 "
                f"당일 반등({intraday_return_pct:+.2f}%) 포착 지연"
            )
        if news_score < 0:
            return (
                f"단기 악재 뉴스 과대 해석({news_score:+.2f}) — "
                f"부정적 헤드라인 대비 저가 매수세 유입({intraday_return_pct:+.2f}%)"
            )
        if expected_composite >= buy_threshold - 0.08:
            return (
                f"매수 문턱 미세 미달(종합 {expected_composite:+.2f} vs "
                f"기준 {buy_threshold:+.2f})로 상승({intraday_return_pct:+.2f}%) 놓침"
            )
        return (
            f"장중 신규 촉매 유입 — 장전 지표({expected_composite:+.2f}) 외 "
            f"장중 수급·가격 급반등({intraday_return_pct:+.2f}%)"
        )

    if verdict == "NEUTRAL":
        return f"중립 관망 판단에 부합하는 안정적 등락({intraday_return_pct:+.2f}%)"

    if planned_category == "AVOID_OR_SELL":
        flow_txt = f"{morning_flow:+.2f}" if morning_flow is not None else "N/A"
        return (
            f"보류·회피 판단 적중 — 수급({flow_txt})·매크로({global_score:+.2f}) 경계 속 "
            f"{intraday_return_pct:+.2f}% 마감"
        )

    return (
        f"{'부분 적중' if verdict == 'PARTIAL' else '선별 매수 적중'} — "
        f"종합 {expected_composite:+.2f}(뉴스 {news_score:+.2f}) 신호 이후 "
        f"{intraday_return_pct:+.2f}% 마감"
    )


def _rebalance_factor_weights(
    current: dict[str, float], deltas: dict[str, float]
) -> dict[str, float]:
    """Adjust 4 factor weights within bounds while guaranteeing exact 1.00 sum."""
    raw = {
        key: _clamp(current[key] + deltas.get(key, 0.0), *_FACTOR_BOUNDS[key])
        for key in _FACTOR_BOUNDS
    }

    for _ in range(16):
        total = sum(raw.values())
        diff = 1.0 - total
        if abs(diff) <= 1e-6:
            break
        if diff > 0:
            adjustable = [
                k for k, v in raw.items() if v < _FACTOR_BOUNDS[k][1] - 1e-6
            ]
            headroom = sum(_FACTOR_BOUNDS[k][1] - raw[k] for k in adjustable)
            if headroom <= 0 or not adjustable:
                break
            for k in adjustable:
                share = (_FACTOR_BOUNDS[k][1] - raw[k]) / headroom
                raw[k] = min(_FACTOR_BOUNDS[k][1], raw[k] + diff * share)
        else:
            adjustable = [
                k for k, v in raw.items() if v > _FACTOR_BOUNDS[k][0] + 1e-6
            ]
            room = sum(raw[k] - _FACTOR_BOUNDS[k][0] for k in adjustable)
            if room <= 0 or not adjustable:
                break
            for k in adjustable:
                share = (raw[k] - _FACTOR_BOUNDS[k][0]) / room
                raw[k] = max(_FACTOR_BOUNDS[k][0], raw[k] + diff * share)

    rounded = {k: round(v, 2) for k, v in raw.items()}
    residual = round(1.0 - sum(rounded.values()), 2)
    if abs(residual) >= 0.01:
        step = 0.01 if residual > 0 else -0.01
        steps_left = int(round(abs(residual) / 0.01))
        for _ in range(steps_left):
            candidates = sorted(
                _FACTOR_BOUNDS,
                key=lambda k: (
                    _FACTOR_BOUNDS[k][1] - rounded[k]
                    if step > 0
                    else rounded[k] - _FACTOR_BOUNDS[k][0]
                ),
                reverse=True,
            )
            for key in candidates:
                lo, hi = _FACTOR_BOUNDS[key]
                cand = round(rounded[key] + step, 2)
                if lo <= cand <= hi:
                    rounded[key] = cand
                    break
    return rounded


def evaluate_daily_post_mortem(
    *,
    today: str,
    day_number: int,
    config: ExperimentConfig,
    premarket_plan: PreMarketStrategyPlan | None,
    today_logs: list[TradeActionLog],
    ref_prices: dict[str, float],
    frames: dict[str, pd.DataFrame],
    intel_eod: GlobalIntelSnapshot,
    flows_eod: dict[str, InvestorFlow],
    evaluations_eod: list[SymbolEvaluationSummary],
) -> tuple[DailyPostMortem, dict[str, dict[str, Any]], dict[str, float]]:
    """Grade today's strategy against closing prices and calibrate tomorrow's parameters."""
    plan_by_sym: dict[str, PreMarketStockPlan] = {}
    if premarket_plan is not None:
        for item in (
            premarket_plan.buy_candidates
            + premarket_plan.watch_list
            + premarket_plan.avoid_or_sell_list
        ):
            plan_by_sym[item.symbol] = item

    eval_by_sym = {ev.symbol: ev for ev in evaluations_eod}
    logs_by_sym: dict[str, list[TradeActionLog]] = {}
    for log in today_logs:
        logs_by_sym.setdefault(log.symbol, []).append(log)

    stock_reviews: list[StockPostMortem] = []
    for sym in config.symbols:
        df = frames.get(sym)
        ev_eod = eval_by_sym.get(sym)
        plan_item = plan_by_sym.get(sym)

        close_px = ref_prices.get(sym, 0.0)
        if close_px <= 0 and df is not None and not df.empty:
            close_px = float(df["close"].iloc[-1])

        if plan_item is not None:
            planned_cat = plan_item.category
            planned_px = plan_item.current_price if plan_item.current_price > 0 else close_px
            expected_comp = plan_item.composite_score
            news_sc = plan_item.news_score
            flow_sc = plan_item.flow_score
            global_sc = plan_item.global_score
            price_sc = plan_item.price_score
            if global_sc == 0.0 or price_sc == 0.0:
                legacy_macro, legacy_price = _extract_legacy_factor_scores(plan_item.rationale)
                if global_sc == 0.0 and legacy_macro is not None:
                    global_sc = legacy_macro
                if price_sc == 0.0 and legacy_price is not None:
                    price_sc = legacy_price
        else:
            if df is not None and len(df) >= 2:
                planned_px = float(df["close"].iloc[-2])
            elif df is not None and not df.empty:
                planned_px = float(df["close"].iloc[-1])
            else:
                planned_px = close_px
            if ev_eod is not None:
                planned_cat = (
                    "BUY_CANDIDATE"
                    if ev_eod.signal > 0
                    else "AVOID_OR_SELL"
                    if ev_eod.signal < 0
                    else "WATCH"
                )
                expected_comp = ev_eod.composite_score
                news_sc = ev_eod.symbol_news_score
                flow_sc = ev_eod.flow_score
                global_sc = ev_eod.global_score
                price_sc = ev_eod.price_score
            else:
                planned_cat = "WATCH"
                expected_comp = 0.0
                news_sc = 0.0
                flow_sc = None
                global_sc = 0.0
                price_sc = 0.0

        executed_action, entry_px = _select_executed_action(logs_by_sym.get(sym, []))
        intraday_ret = (
            round((close_px / planned_px - 1.0) * 100.0, 2)
            if planned_px > 0 and close_px > 0
            else 0.0
        )
        trade_ret = (
            round((close_px / entry_px - 1.0) * 100.0, 2)
            if entry_px is not None and entry_px > 0 and close_px > 0
            else None
        )
        verdict, verdict_label = _classify_stock_verdict(
            planned_cat, executed_action, intraday_ret
        )
        cause = _diagnose_stock_mismatch(
            planned_category=planned_cat,
            verdict=verdict,
            intraday_return_pct=intraday_ret,
            expected_composite=expected_comp,
            buy_threshold=config.news_buy_threshold,
            news_score=news_sc,
            morning_flow=flow_sc,
            eod_flow=flows_eod.get(sym),
            global_score=global_sc,
            price_score=price_sc,
            intel_eod=intel_eod,
        )
        stock_reviews.append(
            StockPostMortem(
                symbol=sym,
                name=KOSPI8_NAME_MAP.get(sym, sym),
                planned_category=planned_cat,
                executed_action=executed_action,
                planned_price=round(planned_px, 2),
                entry_price=round(entry_px, 2) if entry_px is not None else None,
                close_price=round(close_px, 2),
                intraday_return_pct=intraday_ret,
                trade_return_pct=trade_ret,
                verdict=verdict,
                verdict_label=verdict_label,
                expected_composite=round(expected_comp, 2),
                news_score=round(news_sc, 2),
                flow_score=round(flow_sc, 2) if flow_sc is not None else None,
                global_score=round(global_sc, 2),
                price_score=round(price_sc, 2),
                mismatch_cause=cause,
            )
        )

    buy_rets = [
        r.intraday_return_pct for r in stock_reviews if r.planned_category == "BUY_CANDIDATE"
    ]
    avoid_rets = [
        r.intraday_return_pct for r in stock_reviews if r.planned_category == "AVOID_OR_SELL"
    ]
    exec_buy_rets = [r.trade_return_pct for r in stock_reviews if r.trade_return_pct is not None]

    buy_avg = round(sum(buy_rets) / len(buy_rets), 2) if buy_rets else None
    avoid_avg = round(sum(avoid_rets) / len(avoid_rets), 2) if avoid_rets else None
    exec_buy_avg = round(sum(exec_buy_rets) / len(exec_buy_rets), 2) if exec_buy_rets else None
    universe_avg = (
        round(sum(r.intraday_return_pct for r in stock_reviews) / len(stock_reviews), 2)
        if stock_reviews
        else 0.0
    )
    spread = (
        round(buy_avg - avoid_avg, 2)
        if buy_avg is not None and avoid_avg is not None
        else None
    )

    hits = sum(1 for r in stock_reviews if r.verdict == "HIT")
    neutrals = sum(1 for r in stock_reviews if r.verdict == "NEUTRAL")
    partials = sum(1 for r in stock_reviews if r.verdict == "PARTIAL")
    miss_losses = sum(1 for r in stock_reviews if r.verdict == "MISS_LOSS")
    miss_opps = sum(1 for r in stock_reviews if r.verdict == "MISS_OPPORTUNITY")

    hit_rate_pct = (
        round((hits + neutrals + 0.5 * partials) / len(stock_reviews) * 100.0, 1)
        if stock_reviews
        else 0.0
    )

    if (
        hit_rate_pct >= 75.0
        and miss_losses == 0
        and (spread is None or spread >= 1.0)
    ):
        overall_grade: Literal["A", "B", "C", "D"] = "A"
    elif hit_rate_pct >= 60.0 and (spread is None or spread >= 0.0):
        overall_grade = "B"
    elif hit_rate_pct >= 45.0:
        overall_grade = "C"
    else:
        overall_grade = "D"

    current_weights = {
        "news": round(config.news_weight, 2),
        "flow": round(config.flow_weight, 2),
        "global": round(config.global_weight, 2),
        "price": round(config.price_weight, 2),
    }

    factor_stats: dict[str, dict[str, Any]] = {}
    raw_deltas: dict[str, float] = {}
    for factor_key in ("news", "flow", "global", "price"):
        samples: list[tuple[float, float]] = []
        for rev in stock_reviews:
            sc = getattr(rev, f"{factor_key}_score")
            if sc is not None and abs(float(sc)) >= 0.05:
                samples.append((float(sc), rev.intraday_return_pct))

        if samples:
            alignment = round(
                sum(sc * _clamp(ret / 3.0, -1.0, 1.0) for sc, ret in samples) / len(samples),
                3,
            )
            dir_samples = [(sc, ret) for sc, ret in samples if abs(ret) >= 0.3]
            if dir_samples:
                dir_hits = sum(1 for sc, ret in dir_samples if sc * ret > 0)
                dir_hit_rate = round(dir_hits / len(dir_samples) * 100.0, 1)
            else:
                dir_hit_rate = 50.0
        else:
            alignment = 0.0
            dir_hit_rate = 0.0

        delta = 0.0
        if len(samples) >= 2:
            if alignment >= 0.20:
                delta = 0.03
            elif alignment >= 0.08:
                delta = 0.02
            elif alignment <= -0.20:
                delta = -0.03
            elif alignment <= -0.08:
                delta = -0.02

        raw_deltas[factor_key] = delta
        factor_stats[factor_key] = {
            "alignment": alignment,
            "dir_hit_rate": dir_hit_rate,
            "sample_count": len(samples),
            "delta": delta,
        }

    can_tune = (
        config.auto_tune
        and config.strategy == StrategyName.NEWS_CATALYST
        and len(stock_reviews) >= 4
    )
    next_weights = (
        _rebalance_factor_weights(current_weights, raw_deltas)
        if can_tune
        else dict(current_weights)
    )

    param_updates: dict[str, dict[str, Any]] = {}
    factor_diagnostics: list[FactorDiagnostic] = []
    for factor_key in ("news", "flow", "global", "price"):
        stat = factor_stats[factor_key]
        old_w = current_weights[factor_key]
        new_w = next_weights[factor_key]
        if abs(new_w - old_w) >= 0.01:
            param_updates[_FACTOR_CONFIG_KEYS[factor_key]] = {"from": old_w, "to": new_w}
        if stat["sample_count"] == 0:
            diag_txt = "유효 신호 표본 부족으로 가중치 유지"
        elif stat["alignment"] >= 0.08:
            diag_txt = (
                f"예측 방향 일치 (정합도 {stat['alignment']:+.2f}, "
                f"적중률 {stat['dir_hit_rate']:.0f}%)"
                + (f" → 비중 확대 ({old_w:.2f}→{new_w:.2f})" if new_w > old_w else "")
            )
        elif stat["alignment"] <= -0.08:
            diag_txt = (
                f"예측 괴리 발생 (정합도 {stat['alignment']:+.2f}, "
                f"적중률 {stat['dir_hit_rate']:.0f}%)"
                + (f" → 비중 축소 ({old_w:.2f}→{new_w:.2f})" if new_w < old_w else "")
            )
        else:
            diag_txt = (
                f"중립 유효성 (정합도 {stat['alignment']:+.2f}, 적중률 {stat['dir_hit_rate']:.0f}%)"
            )
        factor_diagnostics.append(
            FactorDiagnostic(
                factor=factor_key,
                label=_FACTOR_LABELS[factor_key],
                current_weight=old_w,
                next_weight=new_w,
                directional_hit_rate_pct=stat["dir_hit_rate"],
                alignment_score=stat["alignment"],
                sample_count=stat["sample_count"],
                diagnosis=diag_txt,
            )
        )

    if can_tune:
        if miss_losses >= 1 and buy_avg is not None and buy_avg < -0.5:
            new_thr = min(0.32, round(config.news_buy_threshold + 0.02, 2))
            if abs(new_thr - config.news_buy_threshold) >= 0.005:
                param_updates["news_buy_threshold"] = {
                    "from": config.news_buy_threshold,
                    "to": new_thr,
                }
        elif miss_opps >= 2 and miss_losses == 0 and intel_eod.regime != "RISK_OFF":
            new_thr = max(0.16, round(config.news_buy_threshold - 0.02, 2))
            if abs(new_thr - config.news_buy_threshold) >= 0.005:
                param_updates["news_buy_threshold"] = {
                    "from": config.news_buy_threshold,
                    "to": new_thr,
                }

    symbol_penalties: dict[str, float] = {}
    for rev in stock_reviews:
        if rev.verdict == "MISS_LOSS" and rev.intraday_return_pct <= -1.5:
            symbol_penalties[rev.symbol] = -0.08 if rev.intraday_return_pct <= -3.0 else -0.06

    root_causes: list[str] = []
    for rev in stock_reviews:
        if rev.verdict in {"MISS_LOSS", "MISS_OPPORTUNITY"}:
            root_causes.append(f"[{rev.name}] {rev.verdict_label}: {rev.mismatch_cause}")
    for diag in factor_diagnostics:
        if diag.sample_count >= 2 and diag.alignment_score <= -0.08:
            root_causes.append(
                f"[{diag.label}] 당일 장세와 역방향 괴리(정합도 {diag.alignment_score:+.2f}, "
                f"적중률 {diag.directional_hit_rate_pct:.0f}%)"
            )
    if not root_causes:
        if spread is not None:
            root_causes.append(
                f"장전 선별 전략 유효 — 매수후보 평균 {buy_avg:+.2f}% vs "
                f"보류종목 {avoid_avg:+.2f}% (스프레드 {spread:+.2f}%p)"
            )
        else:
            root_causes.append(
                f"전반적 방향 적중 (적중률 {hit_rate_pct:.1f}%, 오판 손실 {miss_losses}건)"
            )

    tomorrow_reflections: list[str] = []
    weight_changes = [
        f"{_FACTOR_LABELS[fk]} {diff['from']*100:.0f}%→{diff['to']*100:.0f}%"
        for fk, cfg_k in _FACTOR_CONFIG_KEYS.items()
        if (diff := param_updates.get(cfg_k)) is not None
    ]
    if weight_changes:
        tomorrow_reflections.append(f"팩터 가중치 자동 보정: {', '.join(weight_changes)}")
    if (thr_diff := param_updates.get("news_buy_threshold")) is not None:
        direction = "상향(보수화)" if thr_diff["to"] > thr_diff["from"] else "하향(진입 유연화)"
        tomorrow_reflections.append(
            f"매수 문턱 {direction}: +{thr_diff['from']:.2f} → +{thr_diff['to']:.2f}"
        )
    for sym, pen in symbol_penalties.items():
        name = KOSPI8_NAME_MAP.get(sym, sym)
        tomorrow_reflections.append(
            f"{name}({sym}) 1일 경계 감점({pen:+.2f}) 부여 — 익일 재진입 기준 강화"
        )
    if not tomorrow_reflections:
        tomorrow_reflections.append(
            f"전략 적중(등급 {overall_grade})으로 기존 팩터 가중치 및 "
            f"매수 문턱(+{config.news_buy_threshold:.2f}) 유지"
        )

    spread_txt = f" · 선별 스프레드 {spread:+.2f}%p" if spread is not None else ""
    exec_txt = f" · 실체결 평균 {exec_buy_avg:+.2f}%" if exec_buy_avg is not None else ""
    verdict_summary = (
        f"등급 {overall_grade} (방향 적중률 {hit_rate_pct:.1f}%{spread_txt}{exec_txt} · "
        f"오판 {miss_losses}건 / 기회손실 {miss_opps}건)"
    )

    post_mortem = DailyPostMortem(
        date=today,
        day_number=day_number,
        overall_grade=overall_grade,
        verdict_summary=verdict_summary,
        hit_rate_pct=hit_rate_pct,
        buy_candidates_avg_return_pct=buy_avg,
        avoid_list_avg_return_pct=avoid_avg,
        universe_avg_return_pct=universe_avg,
        selection_spread_pct=spread,
        executed_buys_avg_return_pct=exec_buy_avg,
        stock_reviews=stock_reviews,
        factor_diagnostics=factor_diagnostics,
        root_causes=root_causes[:6],
        tomorrow_reflections=tomorrow_reflections[:6],
        parameter_updates=param_updates,
    )
    return post_mortem, param_updates, symbol_penalties
