"""Application configuration and live-trading safety gates."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class LiveTradingDisabledError(RuntimeError):
    """Raised when live Kiwoom execution is requested without dual-flag authorization."""


class Settings(BaseSettings):
    """Runtime settings loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_file=(str(Path(__file__).resolve().parents[1] / ".env"), ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        frozen=True,
    )

    broker_mode: Literal["paper", "kiwoom"] = "paper"
    kiwoom_env: Literal["mock", "live"] = "mock"
    live_trading_enabled: bool = False

    kiwoom_app_key: SecretStr = Field(default=SecretStr(""), repr=False)
    kiwoom_secret_key: SecretStr = Field(default=SecretStr(""), repr=False)
    kiwoom_account_no: str = Field(default="1234567801")
    api_auth_token: SecretStr = Field(default=SecretStr(""), repr=False)
    blob_read_write_token: SecretStr = Field(default=SecretStr(""), repr=False)
    blob_store_id: str = Field(default="")

    initial_paper_cash: float = Field(default=50_000_000.0, gt=0, allow_inf_nan=False)
    max_single_order_krw: float = Field(default=5_000_000.0, gt=0, allow_inf_nan=False)
    max_daily_loss_pct: float = Field(default=3.0, gt=0, le=100.0, allow_inf_nan=False)
    max_position_weight_pct: float = Field(default=40.0, gt=0, le=100.0, allow_inf_nan=False)

    cors_origins: str = "http://localhost:3000"

    @field_validator("cors_origins")
    @classmethod
    def _strip_cors(cls, value: str) -> str:
        cleaned = value.strip()
        origins = [o.strip() for o in cleaned.split(",") if o.strip()]
        if "*" in origins:
            raise ValueError("Wildcard '*' is not permitted in CORS_ORIGINS.")
        return cleaned

    @model_validator(mode="after")
    def _validate_live_config_shape(self) -> Settings:
        if (
            self.kiwoom_env == "live"
            and self.live_trading_enabled
            and not self.api_auth_token.get_secret_value().strip()
        ):
            raise ValueError(
                "API_AUTH_TOKEN is required when KIWOOM_ENV=live and LIVE_TRADING_ENABLED=true."
            )
        if (
            self.kiwoom_env == "live"
            and self.broker_mode == "kiwoom"
            and not self.live_trading_enabled
        ):
            # Allow constructing Settings in tests so KiwoomRestClient raises
            # LiveTradingDisabledError, while kiwoom_base_url still blocks access.
            return self
        return self

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def kiwoom_base_url(self) -> str:
        if self.kiwoom_env == "live":
            if not self.live_trading_enabled:
                raise LiveTradingDisabledError(
                    "Live Kiwoom URL access blocked unless LIVE_TRADING_ENABLED=true."
                )
            return "https://api.kiwoom.com"
        return "https://mockapi.kiwoom.com"

    @property
    def kiwoom_ws_url(self) -> str:
        if self.kiwoom_env == "live":
            if not self.live_trading_enabled:
                raise LiveTradingDisabledError(
                    "Live Kiwoom WebSocket URL access blocked unless LIVE_TRADING_ENABLED=true."
                )
            return "wss://api.kiwoom.com:10000/api/websocket"
        return "wss://mockapi.kiwoom.com:10000/api/websocket"

    def assert_kiwoom_allowed(self) -> None:
        """Enforce the dual-flag live lock before accessing api.kiwoom.com."""
        if self.kiwoom_env == "live" and not self.live_trading_enabled:
            raise LiveTradingDisabledError(
                "Live Kiwoom trading is locked. Both KIWOOM_ENV=live and "
                "LIVE_TRADING_ENABLED=true are required."
            )
        app_key = self.kiwoom_app_key.get_secret_value()
        secret_key = self.kiwoom_secret_key.get_secret_value()
        if not app_key or not secret_key:
            raise ValueError("KIWOOM_APP_KEY and KIWOOM_SECRET_KEY are required in kiwoom mode.")
