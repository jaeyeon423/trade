"""Async global macro, foreign RSS news sentiment, and per-symbol trade filter."""

from __future__ import annotations

import asyncio
import math
import re
import time
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from typing import Any, Literal
from urllib.parse import quote

import httpx

from app.market_intel.models import (
    SYMBOL_SECTOR_MAP,
    GlobalIntelSnapshot,
    InvestorFlow,
    MacroIndicator,
    NewsHeadline,
    SymbolIntelDecision,
)

MACRO_SYMBOLS: tuple[tuple[str, str], ...] = (
    ("^GSPC", "S&P 500"),
    ("^IXIC", "NASDAQ"),
    ("^SOX", "SOX 반도체"),
    ("^VIX", "VIX 공포지수"),
    ("KRW=X", "원/달러 환율"),
)

RSS_FEEDS: tuple[tuple[Literal["macro", "semiconductor", "korea_auto_bio"], str], ...] = (
    (
        "macro",
        "https://news.google.com/rss/search?q="
        "US+stock+market+OR+Federal+Reserve+OR+US+tariffs+when:1d"
        "&hl=en-US&gl=US&ceid=US:en",
    ),
    (
        "semiconductor",
        "https://news.google.com/rss/search?q="
        "Nvidia+OR+semiconductor+stocks+OR+Samsung+Electronics+OR+SK+Hynix+when:1d"
        "&hl=en-US&gl=US&ceid=US:en",
    ),
    (
        "korea_auto_bio",
        "https://news.google.com/rss/search?q="
        "Hyundai+Motor+OR+Kia+OR+Celltrion+OR+Korea+KOSPI+stocks+when:1d"
        "&hl=en-US&gl=US&ceid=US:en",
    ),
)

STRONG_BEARISH: tuple[tuple[str, float], ...] = (
    ("crash", -0.75),
    ("plunge", -0.7),
    ("plunges", -0.7),
    ("slump", -0.6),
    ("tumble", -0.65),
    ("tumbles", -0.65),
    ("sell-off", -0.65),
    ("selloff", -0.65),
    ("recession", -0.7),
    ("rate hike", -0.65),
    ("rate hikes", -0.65),
    ("hawkish", -0.55),
    ("tariff", -0.55),
    ("tariffs", -0.55),
    ("sanction", -0.6),
    ("sanctions", -0.6),
    ("export ban", -0.75),
    ("export curb", -0.7),
    ("export curbs", -0.7),
    ("war", -0.65),
    ("missile", -0.6),
    ("downgrade", -0.6),
    ("downgrades", -0.6),
    ("misses estimates", -0.65),
    ("guidance cut", -0.7),
    ("inflation surge", -0.6),
    ("stagflation", -0.7),
)

MODERATE_BEARISH: tuple[tuple[str, float], ...] = (
    ("falls", -0.35),
    ("fall", -0.3),
    ("drops", -0.35),
    ("drop", -0.3),
    ("slides", -0.35),
    ("fears", -0.35),
    ("concern", -0.3),
    ("concerns", -0.3),
    ("decline", -0.35),
    ("slowdown", -0.35),
    ("weak", -0.3),
    ("pressure", -0.25),
    ("waver", -0.2),
    ("losses", -0.25),
)

STRONG_BULLISH: tuple[tuple[str, float], ...] = (
    ("surge", 0.65),
    ("surges", 0.65),
    ("soar", 0.7),
    ("soars", 0.7),
    ("rally", 0.6),
    ("rallies", 0.6),
    ("rate cut", 0.65),
    ("rate cuts", 0.65),
    ("dovish", 0.55),
    ("beats estimates", 0.65),
    ("record high", 0.7),
    ("breakthrough", 0.6),
    ("tariff pause", 0.7),
    ("trade deal", 0.65),
    ("ceasefire", 0.65),
    ("stimulus", 0.55),
    ("upgrade", 0.55),
    ("upgrades", 0.55),
    ("strong demand", 0.6),
    ("ai boom", 0.65),
)

MODERATE_BULLISH: tuple[tuple[str, float], ...] = (
    ("rises", 0.35),
    ("rise", 0.3),
    ("gains", 0.35),
    ("gain", 0.3),
    ("rebound", 0.4),
    ("rebounds", 0.4),
    ("recover", 0.35),
    ("recovers", 0.4),
    ("recovers losses", 0.45),
    ("climbs", 0.35),
    ("optimism", 0.35),
    ("resilient", 0.3),
    ("growth", 0.3),
    ("boost", 0.35),
    ("bucks trend", 0.4),
)

CONTRAST_REBOUND_PHRASES: tuple[str, ...] = (
    "despite",
    "recovers losses",
    "bucks trend",
    "shakes off",
)

SECTOR_KEYWORDS: dict[str, tuple[str, ...]] = {
    "semiconductor": (
        "semiconductor",
        "chip",
        "chips",
        "nvidia",
        "amd",
        "tsmc",
        "hbm",
        "dram",
        "memory",
        "samsung",
        "sk hynix",
        "hynix",
        "ai chip",
        "philadelphia semiconductor",
    ),
    "internet": ("google", "meta", "amazon", "naver", "kakao", "software", "cloud", "ai"),
    "auto": ("hyundai", "kia", "ev", "electric vehicle", "auto", "automaker", "tariff"),
    "financial": ("bank", "banks", "fed", "rate", "yield", "treasury", "kb financial"),
    "bio": ("biotech", "pharma", "fda", "celltrion", "biosimilar", "drug"),
}


def _match_keywords(
    lowered: str, lexicon: tuple[tuple[str, float], ...]
) -> tuple[float, list[str]]:
    score = 0.0
    matched: list[str] = []
    for phrase, weight in lexicon:
        pattern = rf"\b{re.escape(phrase)}\b"
        if re.search(pattern, lowered):
            score += weight
            matched.append(phrase)
    return score, matched


def score_headline(title: str) -> tuple[float, list[str]]:
    """Score an English financial news headline in [-1.0, 1.0] with contrast handling."""
    lowered = title.lower()
    bear_strong, bear_s_kw = _match_keywords(lowered, STRONG_BEARISH)
    bear_mod, bear_m_kw = _match_keywords(lowered, MODERATE_BEARISH)
    bull_strong, bull_s_kw = _match_keywords(lowered, STRONG_BULLISH)
    bull_mod, bull_m_kw = _match_keywords(lowered, MODERATE_BULLISH)

    bear_total = bear_strong + bear_mod
    bull_total = bull_strong + bull_mod

    has_contrast = any(phrase in lowered for phrase in CONTRAST_REBOUND_PHRASES)
    if has_contrast and bull_total > 0 and bear_total < 0:
        bear_total *= 0.4

    raw = max(-1.0, min(1.0, bull_total + bear_total))
    matched = bull_s_kw + bull_m_kw + bear_s_kw + bear_m_kw
    # Deduplicate preserving order
    seen: set[str] = set()
    uniq_matched: list[str] = []
    for kw in matched:
        if kw not in seen:
            seen.add(kw)
            uniq_matched.append(kw)
    return round(raw, 2), uniq_matched


def _clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, val))


def evaluate_symbol_intel(
    intel: GlobalIntelSnapshot,
    symbol: str,
    *,
    flow: InvestorFlow | None = None,
    held_return_pct: float | None = None,
) -> SymbolIntelDecision:
    """Combine global macro, sector news sentiment, and Kiwoom flow into a trade decision."""
    sector = SYMBOL_SECTOR_MAP.get(symbol, "general")
    if intel.regime == "RISK_OFF":
        stop_mult = 0.75
    elif intel.tighten_stops:
        stop_mult = 0.85
    else:
        stop_mult = 1.0

    macro_map = {m.symbol: m for m in intel.macro_indicators}
    sox_1d = macro_map["^SOX"].change_1d_pct if "^SOX" in macro_map else 0.0
    sector_score = intel.sector_scores.get(sector, intel.news_score)

    block_reasons: list[str] = []
    if intel.regime == "RISK_OFF":
        detail = ", ".join(intel.risk_off_reasons[:2]) or "글로벌 Risk-Off 경보"
        block_reasons.append(f"매크로 RISK_OFF({detail})")

    if sector == "semiconductor" and (sox_1d <= -2.5 or sector_score <= -0.45):
        block_reasons.append(
            f"반도체 섹터 악화(SOX {sox_1d:+.2f}%, 뉴스 {sector_score:+.2f})"
        )
    elif sector_score <= -0.55:
        block_reasons.append(f"{sector} 섹터 해외뉴스 급락({sector_score:+.2f})")

    if (
        flow is not None
        and flow.foreign_net_3d < 0
        and flow.institution_net_3d < 0
        and flow.foreign_net_1d < 0
    ):
        block_reasons.append("외국인·기관 동반 순매도 지속")

    allow_buy = len(block_reasons) == 0
    size_mult = intel.buy_size_multiplier if allow_buy else 0.0
    if allow_buy and flow is not None:
        if (
            flow.foreign_net_3d > 0
            and flow.institution_net_3d > 0
            and intel.regime in {"NEUTRAL", "RISK_ON"}
        ):
            size_mult = min(1.2, round(size_mult * 1.1, 2))
        elif flow.foreign_net_1d < 0 and flow.foreign_net_3d < 0:
            size_mult = round(size_mult * 0.7, 2)

    force_exit = (
        held_return_pct is not None
        and held_return_pct <= -1.5
        and intel.regime == "RISK_OFF"
        and (
            (flow is not None and flow.flow_score <= -0.5)
            or sector_score <= -0.4
            or (flow is None and intel.combined_score <= -0.5)
        )
    )

    if force_exit:
        reason = (
            f"RISK_OFF({intel.combined_score:+.2f}) + 평가손실 {held_return_pct:+.2f}% "
            f"+ 섹터/수급 악화로 방어 청산"
        )
    elif not allow_buy:
        reason = " / ".join(block_reasons)
    else:
        flow_note = f", 수급 {flow.flow_score:+.2f}" if flow is not None else ""
        reason = (
            f"{intel.regime} (종합 {intel.combined_score:+.2f}, 비중 {size_mult:.2f}x"
            f"{flow_note})"
        )

    return SymbolIntelDecision(
        symbol=symbol,
        sector=sector,
        allow_buy=allow_buy,
        size_multiplier=round(size_mult, 2),
        stop_multiplier=stop_mult,
        force_defensive_exit=force_exit,
        reason=reason,
    )


class GlobalMarketIntelService:
    """Fetches and caches Yahoo Finance global macro and Google News foreign RSS feeds."""

    def __init__(
        self,
        *,
        http_client: httpx.AsyncClient | None = None,
        ttl_seconds: float = 600.0,
        enabled: bool = True,
    ) -> None:
        self._http = http_client
        self._ttl_seconds = ttl_seconds
        self._enabled = enabled
        self._lock = asyncio.Lock()
        self._cached: GlobalIntelSnapshot | None = None
        self._cached_at = 0.0

    async def get_snapshot(self, *, force_refresh: bool = False) -> GlobalIntelSnapshot:
        if not self._enabled:
            return GlobalIntelSnapshot(
                fetched_at=datetime.now(tz=UTC).isoformat(),
                regime="NEUTRAL",
                buy_size_multiplier=1.0,
                tighten_stops=False,
                degraded=False,
            )

        async with self._lock:
            now_mono = time.monotonic()
            if (
                not force_refresh
                and self._cached is not None
                and (now_mono - self._cached_at) < self._ttl_seconds
            ):
                return self._cached

            snapshot = await self._build_snapshot()
            self._cached = snapshot
            self._cached_at = time.monotonic()
            return snapshot

    async def _build_snapshot(self) -> GlobalIntelSnapshot:
        headers = {"User-Agent": "Mozilla/5.0 (compatible; KiwoomQuantDesk/1.0)"}
        owns_client = self._http is None
        client = self._http or httpx.AsyncClient(
            timeout=8.0, headers=headers, follow_redirects=True
        )
        try:
            macro_task = self._fetch_macro(client)
            news_task = self._fetch_foreign_news(client)
            indicators, headlines = await asyncio.gather(macro_task, news_task)
        finally:
            if owns_client:
                await client.aclose()

        if not indicators and not headlines:
            return GlobalIntelSnapshot(
                fetched_at=datetime.now(tz=UTC).isoformat(),
                regime="NEUTRAL",
                buy_size_multiplier=1.0,
                tighten_stops=False,
                risk_off_reasons=["외부 매크로/뉴스 수집 지연 — 기본 차트 방어 모드로 동작"],
                degraded=True,
            )

        macro_map = {m.symbol: m for m in indicators}
        macro_score = self._compute_macro_score(macro_map)
        news_score, sector_scores = self._compute_news_scores(headlines)
        if indicators and headlines:
            combined = 0.55 * macro_score + 0.45 * news_score
        elif indicators:
            combined = macro_score
        else:
            combined = news_score
        combined = round(_clamp(combined, -1.0, 1.0), 2)

        sp_1d = macro_map["^GSPC"].change_1d_pct if "^GSPC" in macro_map else 0.0
        nq_1d = macro_map["^IXIC"].change_1d_pct if "^IXIC" in macro_map else 0.0
        sox_1d = macro_map["^SOX"].change_1d_pct if "^SOX" in macro_map else 0.0
        vix_px = macro_map["^VIX"].price if "^VIX" in macro_map else 18.0
        krw_1d = macro_map["KRW=X"].change_1d_pct if "KRW=X" in macro_map else 0.0

        reasons: list[str] = []
        if nq_1d <= -2.0:
            reasons.append(f"NASDAQ 1일 {nq_1d:+.2f}% 급락")
        if sp_1d <= -1.8:
            reasons.append(f"S&P 500 1일 {sp_1d:+.2f}% 하락")
        if sox_1d <= -2.0:
            reasons.append(f"SOX 반도체 1일 {sox_1d:+.2f}% 약세")
        if vix_px >= 28.0:
            reasons.append(f"VIX 공포지수 {vix_px:.1f} 급등")
        elif vix_px >= 20.0:
            reasons.append(f"VIX 변동성 경계({vix_px:.1f})")
        if krw_1d >= 1.0:
            reasons.append(f"원/달러 환율 {krw_1d:+.2f}% 급등")
        if news_score <= -0.25:
            reasons.append(f"해외뉴스 감성 악화({news_score:+.2f})")

        if combined <= -0.35 or nq_1d <= -2.0 or sp_1d <= -1.8 or vix_px >= 28.0:
            regime: Literal["RISK_OFF", "CAUTION", "NEUTRAL", "RISK_ON"] = "RISK_OFF"
            buy_mult = 0.0
            tighten = True
        elif combined <= -0.12 or vix_px >= 20.0 or sox_1d <= -2.0:
            regime = "CAUTION"
            buy_mult = 0.5
            tighten = True
        elif combined >= 0.25 and vix_px < 20.0:
            regime = "RISK_ON"
            buy_mult = 1.15
            tighten = False
        else:
            regime = "NEUTRAL"
            buy_mult = 1.0
            tighten = False

        return GlobalIntelSnapshot(
            fetched_at=datetime.now(tz=UTC).isoformat(),
            macro_indicators=indicators,
            headlines=headlines,
            macro_score=round(macro_score, 2),
            news_score=round(news_score, 2),
            sector_scores=sector_scores,
            combined_score=combined,
            regime=regime,
            buy_size_multiplier=buy_mult,
            tighten_stops=tighten,
            risk_off_reasons=reasons,
            degraded=(len(indicators) == 0 or len(headlines) == 0),
        )

    @staticmethod
    def _compute_macro_score(macro_map: dict[str, MacroIndicator]) -> float:
        parts: list[float] = []
        if "^GSPC" in macro_map:
            parts.append(_clamp(macro_map["^GSPC"].change_1d_pct / 2.5, -1.0, 1.0))
        if "^IXIC" in macro_map:
            parts.append(_clamp(macro_map["^IXIC"].change_1d_pct / 3.0, -1.0, 1.0))
        if "^SOX" in macro_map:
            parts.append(_clamp(macro_map["^SOX"].change_1d_pct / 3.5, -1.0, 1.0))
        if "^VIX" in macro_map:
            vix = macro_map["^VIX"].price
            vix_score = _clamp((20.0 - vix) / 10.0, -1.0, 0.5)
            parts.append(vix_score)
        if "KRW=X" in macro_map:
            parts.append(_clamp(-macro_map["KRW=X"].change_1d_pct / 1.5, -1.0, 0.5))
        return sum(parts) / len(parts) if parts else 0.0

    @staticmethod
    def _compute_news_scores(
        headlines: list[NewsHeadline],
    ) -> tuple[float, dict[str, float]]:
        if not headlines:
            return 0.0, {sector: 0.0 for sector in set(SYMBOL_SECTOR_MAP.values())}

        weighted_sum = 0.0
        weight_total = 0.0
        sector_vals: dict[str, list[float]] = {
            sector: [] for sector in set(SYMBOL_SECTOR_MAP.values())
        }
        for h in headlines:
            weight = 1.5 if abs(h.sentiment_score) >= 0.4 else 1.0
            weighted_sum += h.sentiment_score * weight
            weight_total += weight
            lowered = h.title.lower()
            for sector, keywords in SECTOR_KEYWORDS.items():
                if any(kw in lowered for kw in keywords) or (
                    sector == "semiconductor" and h.category == "semiconductor"
                ):
                    sector_vals[sector].append(h.sentiment_score)

        overall = _clamp(weighted_sum / max(weight_total, 1.0), -1.0, 1.0)
        sector_scores: dict[str, float] = {}
        for sector, vals in sector_vals.items():
            if vals:
                sector_scores[sector] = round(
                    _clamp(0.7 * (sum(vals) / len(vals)) + 0.3 * overall, -1.0, 1.0), 2
                )
            else:
                sector_scores[sector] = round(overall, 2)
        return round(overall, 2), sector_scores

    async def _fetch_macro(self, client: httpx.AsyncClient) -> list[MacroIndicator]:
        async def _one(symbol: str, name: str) -> MacroIndicator | None:
            encoded = quote(symbol, safe="")
            url = (
                f"https://query1.finance.yahoo.com/v8/finance/chart/{encoded}"
                "?range=10d&interval=1d"
            )
            try:
                resp = await client.get(url)
                if resp.status_code != 200:
                    return None
                payload: dict[str, Any] = resp.json()
                result_list = payload.get("chart", {}).get("result") or []
                if not result_list:
                    return None
                result = result_list[0]
                meta = result.get("meta") or {}
                raw_closes = (
                    ((result.get("indicators") or {}).get("quote") or [{}])[0].get("close")
                    or []
                )
                closes = [
                    float(c)
                    for c in raw_closes
                    if c is not None and math.isfinite(float(c)) and float(c) > 0
                ]
                latest = float(meta.get("regularMarketPrice") or 0.0)
                if not closes and latest <= 0:
                    return None
                if latest <= 0:
                    latest = closes[-1]
                prev_close = (
                    closes[-2]
                    if len(closes) >= 2
                    else float(meta.get("chartPreviousClose") or latest)
                )
                base_5d = closes[-6] if len(closes) >= 6 else (closes[0] if closes else prev_close)
                chg_1d = ((latest / prev_close) - 1.0) * 100.0 if prev_close > 0 else 0.0
                chg_5d = ((latest / base_5d) - 1.0) * 100.0 if base_5d > 0 else 0.0
                return MacroIndicator(
                    symbol=symbol,
                    name=name,
                    price=round(latest, 2),
                    change_1d_pct=round(chg_1d, 2),
                    change_5d_pct=round(chg_5d, 2),
                )
            except Exception:
                return None

        results = await asyncio.gather(*(_one(sym, name) for sym, name in MACRO_SYMBOLS))
        return [item for item in results if item is not None]

    async def _fetch_foreign_news(self, client: httpx.AsyncClient) -> list[NewsHeadline]:
        async def _one(
            category: Literal["macro", "semiconductor", "korea_auto_bio"], url: str
        ) -> list[NewsHeadline]:
            try:
                resp = await client.get(url)
                if resp.status_code != 200 or len(resp.content) > 512_000:
                    return []
                root = ET.fromstring(resp.text)
                items = root.findall(".//item")
                parsed: list[NewsHeadline] = []
                for item in items[:8]:
                    raw_title = (item.findtext("title") or "").strip()
                    if not raw_title:
                        continue
                    source_el = item.find("source")
                    source = (source_el.text or "").strip() if source_el is not None else ""
                    if not source and " - " in raw_title:
                        raw_title, source = raw_title.rsplit(" - ", 1)
                    score, keywords = score_headline(raw_title)
                    parsed.append(
                        NewsHeadline(
                            title=raw_title[:240],
                            source=source[:60] or "Foreign Wire",
                            published_at=(item.findtext("pubDate") or "").strip(),
                            link=(item.findtext("link") or "").strip(),
                            category=category,
                            sentiment_score=score,
                            matched_keywords=keywords,
                        )
                    )
                return parsed
            except Exception:
                return []

        nested = await asyncio.gather(*(_one(cat, url) for cat, url in RSS_FEEDS))
        seen_titles: set[str] = set()
        merged: list[NewsHeadline] = []
        for batch in nested:
            for item in batch:
                norm = item.title.lower().strip()
                if norm not in seen_titles:
                    seen_titles.add(norm)
                    merged.append(item)
        # Prioritize headlines with strong matched catalysts first, keeping up to 10
        merged.sort(key=lambda h: abs(h.sentiment_score), reverse=True)
        return merged[:10]
