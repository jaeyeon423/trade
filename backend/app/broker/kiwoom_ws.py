"""Kiwoom Securities WebSocket packet builder and tick normalizer."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from app.models.schemas import QuoteTick

MAX_WS_SYMBOLS = 200


def _parse_signed_num(raw: Any, default: float = 0.0) -> float:
    if raw is None or raw == "":
        return default
    try:
        return float(str(raw).replace(",", "").strip())
    except ValueError:
        return default


class KiwoomWebSocketClient:
    """Builds Kiwoom WebSocket LOGIN/REG packets and parses real-time ticks."""

    def __init__(self, ws_url: str) -> None:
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
        return {
            "trnm": "REG",
            "screen_no": screen_no,
            "code_list": symbol_list,
            "fid_list": list(fids),
        }

    @staticmethod
    def parse_tick_message(
        message: dict[str, Any], symbol_names: dict[str, str] | None = None
    ) -> QuoteTick | None:
        """Normalize a Kiwoom REAL tick payload into QuoteTick, or None for control frames."""
        if message.get("trnm") != "REAL":
            return None
        entries = message.get("data") or []
        if not entries:
            return None
        entry = entries[0]
        symbol = str(entry.get("item", "")).strip()
        if not symbol:
            return None
        values = entry.get("values") or {}
        price = abs(_parse_signed_num(values.get("10")))
        change = _parse_signed_num(values.get("11"))
        change_pct = _parse_signed_num(values.get("12"))
        volume = int(abs(_parse_signed_num(values.get("13"))))
        name = (symbol_names or {}).get(symbol, symbol)
        return QuoteTick(
            symbol=symbol,
            name=name,
            price=price,
            change=change,
            change_pct=change_pct,
            volume=volume,
        )
