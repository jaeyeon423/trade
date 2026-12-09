"""Kiwoom Securities WebSocket packet builder and tick normalizer."""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from typing import Any
from urllib.parse import urlparse

from app.config import LiveTradingDisabledError, Settings
from app.models.schemas import QuoteTick

MAX_WS_SYMBOLS = 200
KRX_SYMBOL_RE = re.compile(r"^\d{6}$")


def _parse_signed_num(raw: Any, default: float = 0.0) -> float:
    if raw is None or raw == "":
        return default
    try:
        val = float(str(raw).replace(",", "").strip())
        return val if math.isfinite(val) else default
    except ValueError:
        return default


class KiwoomWebSocketClient:
    """Builds Kiwoom WebSocket LOGIN/REG packets and parses real-time ticks."""

    def __init__(self, ws_url: str, settings: Settings | None = None) -> None:
        parsed = urlparse(ws_url)
        if parsed.scheme != "wss":
            raise ValueError("Kiwoom WebSocket URL must use wss://")
        is_live_authorized = (
            settings is not None
            and settings.kiwoom_env == "live"
            and settings.live_trading_enabled
        )
        is_live_host = parsed.hostname is not None and parsed.hostname.lower() == "api.kiwoom.com"
        if is_live_host and not is_live_authorized:
            raise LiveTradingDisabledError(
                "Live Kiwoom WebSocket URL requires KIWOOM_ENV=live and LIVE_TRADING_ENABLED=true."
            )
        self.ws_url = ws_url

    @staticmethod
    def build_login_packet(token: str) -> dict[str, str]:
        if not token:
            raise ValueError("WebSocket login requires a non-empty access token")
        return {"trnm": "LOGIN", "token": token}

    @staticmethod
    def build_register_packet(
        symbols: Sequence[str],
        fids: Sequence[str] = ("0B",),
        screen_no: str = "1000",
    ) -> dict[str, Any]:
        symbol_list = list(symbols)
        if not symbol_list:
            raise ValueError("At least one symbol is required for WebSocket registration")
        if len(symbol_list) > MAX_WS_SYMBOLS:
            raise ValueError(
                f"Kiwoom WebSocket supports at most {MAX_WS_SYMBOLS} symbols per session"
            )
        for sym in symbol_list:
            if not KRX_SYMBOL_RE.fullmatch(sym):
                raise ValueError(f"Invalid 6-digit KRX symbol for WebSocket REG: {sym}")
        return {
            "trnm": "REG",
            "screen_no": screen_no,
            "code_list": symbol_list,
            "fid_list": list(fids),
        }

    @staticmethod
    def parse_tick_messages(
        message: dict[str, Any], symbol_names: dict[str, str] | None = None
    ) -> list[QuoteTick]:
        """Normalize all entries in a Kiwoom REAL tick payload into QuoteTick objects."""
        if not isinstance(message, dict) or message.get("trnm") != "REAL":
            return []
        entries = message.get("data")
        if not isinstance(entries, list):
            return []
        ticks: list[QuoteTick] = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            symbol = str(entry.get("item", "")).strip()
            if not symbol:
                continue
            values = entry.get("values") or {}
            if not isinstance(values, dict):
                continue
            price = abs(_parse_signed_num(values.get("10")))
            change = _parse_signed_num(values.get("11"))
            change_pct = _parse_signed_num(values.get("12"))
            volume = int(abs(_parse_signed_num(values.get("13"))))
            name = (symbol_names or {}).get(symbol, symbol)
            ticks.append(
                QuoteTick(
                    symbol=symbol,
                    name=name,
                    price=price,
                    change=change,
                    change_pct=change_pct,
                    volume=volume,
                )
            )
        return ticks

    @classmethod
    def parse_tick_message(
        cls, message: dict[str, Any], symbol_names: dict[str, str] | None = None
    ) -> QuoteTick | None:
        ticks = cls.parse_tick_messages(message, symbol_names=symbol_names)
        return ticks[0] if ticks else None
