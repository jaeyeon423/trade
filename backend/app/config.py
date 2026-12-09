"""Application configuration and live-trading safety gates."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class LiveTradingDisabledError(RuntimeError):
    """Raised when live Kiwoom execution is requested without dual-flag authorization."""


class Settings(BaseSettings):
    """Runtime settings loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_file=(str(Path(__file__).resolve().parents[1] / ".env"), ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    broker_mode: Literal["paper", "kiwoom"] = "paper"
    kiwoom_env: Literal["mock", "live"] = "mock"
    live_trading_enabled: bool = False

    kiwoom_app_key: str = Field(default="", repr=False)
    kiwoom_secret_key: str = Field(default="", repr=False)
    kiwoom_account_no: str = Field(default="1234567801")

    initial_paper_cash: float = Field(default=50_000_000.0, gt=0)
    max_single_order_krw: float = Field(default=5_000_000.0, gt=0)
    max_daily_loss_pct: float = Field(default=3.0, gt=0, le=100.0)
    max_position_weight_pct: float = Field(default=40.0, gt=0, le=100.0)

    cors_origins: str = "http://localhost:3000"

    @field_validator("cors_origins")
    @classmethod
    def _strip_cors(cls, value: str) -> str:
        return value.strip()

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def kiwoom_base_url(self) -> str:
        if self.kiwoom_env == "live":
            return "https://api.kiwoom.com"
        return "https://mockapi.kiwoom.com"

    @property
    def kiwoom_ws_url(self) -> str:
        if self.kiwoom_env == "live":
            return "wss://api.kiwoom.com:10000/api/websocket"
        return "wss://mockapi.kiwoom.com:10000/api/websocket"

    def assert_kiwoom_allowed(self) -> None:
        """Enforce the dual-flag live lock before accessing api.kiwoom.com."""
        if self.kiwoom_env == "live" and not self.live_trading_enabled:
            raise LiveTradingDisabledError(
                "Live Kiwoom trading is locked. Both KIWOOM_ENV=live and "
                "LIVE_TRADING_ENABLED=true are required."
            )
        if not self.kiwoom_app_key or not self.kiwoom_secret_key:
            raise ValueError("KIWOOM_APP_KEY and KIWOOM_SECRET_KEY are required in kiwoom mode.")
