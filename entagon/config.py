from functools import lru_cache
from typing import Any, get_args

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="ENTAGON_", env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    @model_validator(mode="before")
    @classmethod
    def _blank_optional_is_unset(cls, values: Any) -> Any:
        # A blank line in .env (`ENTAGON_MT5_LOGIN=`) means "not set", not an empty string
        # that then fails to parse as int.
        if not isinstance(values, dict):
            return values
        values = dict(values)
        for name, field in cls.model_fields.items():
            if values.get(name) == "" and type(None) in get_args(field.annotation):
                values[name] = None
        return values

    app_name: str = "Entagon"
    database_url: str = "postgresql+psycopg://ubuntu:ubuntu@localhost:5432/entagon"
    # Fernet key (urlsafe base64, 32 bytes). Optional: when unset the server creates one
    # on first use and keeps it in this file (mode 0600).
    encryption_key: str | None = None
    key_file: str = ".entagon/encryption.key"
    api_url: str = "http://127.0.0.1:8000"
    api_token: str | None = None
    # Serve the desk and the API without a token: every request acts as one local operator.
    # This is the default; set ENTAGON_AUTH_DISABLED=false to require bearer tokens again.
    auth_disabled: bool = True
    local_user_email: str = "local@entagon.local"

    rate_limit_per_minute: int = 240
    stream_interval_seconds: float = 5.0
    news_timeout_seconds: float = 5.0
    # Comma separated extra hosts the news fetch may contact.
    news_extra_hosts: str = ""
    cors_origins: str = ""

    # ---------------------------------------------------------------- ML layer
    # Trained XGBoost artifacts and downloaded candle dumps.
    model_dir: str = ".entagon/models"
    cache_dir: str = ".entagon/cache"
    ml_horizon: int = 5
    ml_min_confidence: float = 0.60
    # Minimum rows before training will run (~6 months of 1h candles).
    ml_min_rows: int = 2000
    # Oldest share of the dataset used to fit; the newest rest is the out-of-sample test.
    ml_train_fraction: float = 0.80
    # A model is only shipped when its out-of-sample AUC clears this floor.
    ml_gate_min_auc: float = 0.50
    # On the first analysis of a symbol with no model, pull history and train one in place.
    ml_auto_train: bool = True
    # Years of public history the auto-train pulls.
    ml_history_years: float = 3.0
    # What the shipped model predicts: "direction" (close up in h bars) or "regime" (a move
    # larger than the ATR multiple happens at all). Regime is the default because a direction
    # label on 1h crypto sits at chance level (AUC ~0.51) and never clears the gate.
    ml_label: str = "regime"
    # A forward move counts as a tradeable regime when it beats ATR by this multiple.
    ml_regime_atr_multiple: float = 1.0
    # Retrain a shipped model when it is older than this many days (0 turns the schedule off).
    ml_retrain_days: float = 7.0

    # ---------------------------------------------------------------- market data
    # Comma separated ccxt exchanges tried in order when the platform's own data feed fails
    # (HTTP 451 geo-block, outage). "auto" uses bybit then kraken for crypto.
    market_failover_exchanges: str = "bybit,kraken"
    # Refuse a market order when the bid/ask spread is wider than this share of mid price.
    max_spread_pct: float = 0.15

    # ---------------------------------------------------------------- MT5 bridge
    mt5_bridge_url: str | None = None
    mt5_bridge_token: str | None = None
    mt5_path: str | None = None
    mt5_login: int | None = None
    mt5_password: str | None = None
    mt5_server: str | None = None

    # ---------------------------------------------------------------- LLM layer
    llm_provider: str | None = None
    llm_model: str | None = None
    llm_api_key: str | None = None
    llm_base_url: str | None = None
    llm_timeout_seconds: float = 45.0
    llm_max_retries: int = 2
    llm_max_output_tokens: int = 900
    llm_temperature: float = 0.2
    # Prices per million tokens, used for the cost column of every trace.
    llm_price_json: str = ""
    # Comma separated providers tried in order when the primary keeps failing (429 quota,
    # outage). Only providers whose API key is exported in this process are used.
    llm_fallback_providers: str = "openai,anthropic,gemini"

    # ---------------------------------------------------------------- execution
    # Analyse-only unless the caller explicitly asks to execute.
    auto_execute: bool = False
    risk_per_trade_pct: float = 0.5
    min_risk_reward: float = 1.5
    max_open_positions: int = 3
    # "spot" for cash accounts, "swap" for perpetual futures (needed to short).
    crypto_market: str = "spot"
    daily_loss_limit_pct: float = 3.0
    # Move the stop to break-even once price has run this many initial-risk units (R).
    breakeven_at_r: float = 1.0
    # After that, trail the stop this many ATRs behind price (ATR is frozen at entry).
    trail_atr_multiple: float = 2.0
    # Start trailing only after this many R of profit.
    trail_start_r: float = 1.5
    # Stop opening new positions on a symbol after this many losing closes in a row ...
    cooldown_losses: int = 2
    # ... for this many hours.
    cooldown_hours: float = 6.0
    # Cap the absolute notional of same-direction exposure at this multiple of equity.
    max_directional_exposure: float = 2.0
    # Reject a new position when its return correlation with an open same-side one is this high.
    max_correlation: float = 0.8
    # Halve risk per trade while the account equity curve is below its own moving average
    # by more than this percentage (0 turns the throttle off).
    equity_throttle_drawdown_pct: float = 5.0
    # Compare broker positions with the book at the start of every pass.
    reconcile_on_pass: bool = True
    # Close book rows the broker does not report (position closed manually outside Entagon).
    reconcile_close_missing: bool = False

    # ---------------------------------------------------------------- reporting
    # Telegram report of every fill; both values are needed, otherwise sending is skipped.
    telegram_bot_token: str | None = None
    telegram_chat_id: str | None = None
    telegram_timeout_seconds: float = 5.0
    trade_history_path: str = ".entagon/trade_history.csv"


@lru_cache
def get_settings() -> Settings:
    return Settings()
