"""Pydantic v2 models for global macro indicators, foreign news sentiment, and flow."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

SYMBOL_SECTOR_MAP: dict[str, str] = {
    "005930": "semiconductor",
    "000660": "semiconductor",
    "035420": "internet",
    "035720": "internet",
    "005380": "auto",
    "000270": "auto",
    "105560": "financial",
    "068270": "bio",
}


class MacroIndicator(BaseModel):
    symbol: str
    name: str
    price: float
    change_1d_pct: float
    change_5d_pct: float


class NewsHeadline(BaseModel):
    title: str
    source: str
    published_at: str
    link: str = ""
    category: Literal["macro", "semiconductor", "korea_auto_bio"]
    sentiment_score: float
    matched_keywords: list[str] = Field(default_factory=list)


class InvestorFlow(BaseModel):
    symbol: str
    date: str
    foreign_net_1d: float
    institution_net_1d: float
    foreign_net_3d: float
    institution_net_3d: float
    flow_score: float
    summary: str


class GlobalIntelSnapshot(BaseModel):
    fetched_at: str
    macro_indicators: list[MacroIndicator] = Field(default_factory=list)
    headlines: list[NewsHeadline] = Field(default_factory=list)
    macro_score: float = 0.0
    news_score: float = 0.0
    sector_scores: dict[str, float] = Field(default_factory=dict)
    combined_score: float = 0.0
    regime: Literal["RISK_OFF", "CAUTION", "NEUTRAL", "RISK_ON"] = "NEUTRAL"
    buy_size_multiplier: float = 1.0
    tighten_stops: bool = False
    risk_off_reasons: list[str] = Field(default_factory=list)
    degraded: bool = False


class SymbolIntelDecision(BaseModel):
    symbol: str
    sector: str
    allow_buy: bool
    size_multiplier: float
    stop_multiplier: float
    force_defensive_exit: bool
    reason: str
