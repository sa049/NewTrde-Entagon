import uuid
from datetime import datetime, timezone
from typing import Generic, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Environment = Literal["paper", "testnet", "live"]
Side = Literal["long", "short"]
Strategy = Literal["momentum", "mean_reversion", "breakout", "ai_discretionary", "manual"]
AIProvider = Literal["openai", "anthropic", "gemini", "google", "openrouter", "mlai", "custom"]

STRATEGIES = ("momentum", "mean_reversion", "breakout", "ai_discretionary", "manual")


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _ensure_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


T = TypeVar("T")


class Page(BaseModel, Generic[T]):
    items: list[T]
    next_cursor: str | None = None
    limit: int


class CredentialSummary(BaseModel):
    id: uuid.UUID
    environment: Environment
    label: str
    key_hint: str


class PlatformOut(BaseModel):
    id: str
    name: str
    kind: Literal["crypto", "forex"]
    supports_testnet: bool
    supports_paper: bool
    docs_url: str | None = None
    credentials: list[CredentialSummary] = []


class PlatformList(BaseModel):
    items: list[PlatformOut]


class CredentialIn(StrictModel):
    platform_id: str = Field(min_length=2, max_length=40)
    environment: Environment
    label: str = Field(default="", max_length=80)
    api_key: str | None = Field(default=None, max_length=512)
    api_secret: str | None = Field(default=None, max_length=512)

    @model_validator(mode="after")
    def _keys(self) -> "CredentialIn":
        if self.environment != "paper":
            if not self.api_key or len(self.api_key) < 4:
                raise ValueError("api_key is required for testnet/live credentials")
            if not self.api_secret or len(self.api_secret) < 8:
                raise ValueError("api_secret is required for testnet/live credentials")
        return self


class CredentialUpdate(StrictModel):
    label: str | None = Field(default=None, max_length=80)
    api_key: str | None = Field(default=None, min_length=4, max_length=512)
    api_secret: str | None = Field(default=None, min_length=8, max_length=512)


class CredentialOut(BaseModel):
    id: uuid.UUID
    platform_id: str
    environment: Environment
    label: str
    key_hint: str
    created_at: datetime
    updated_at: datetime


class BalanceOut(BaseModel):
    platform_id: str
    environment: Environment
    currency: str
    free: float
    locked: float
    equity: float
    updated_at: datetime


class BalanceIn(StrictModel):
    platform_id: str
    environment: Environment
    currency: str = Field(min_length=2, max_length=12)
    free: float = Field(ge=0)
    locked: float = Field(default=0.0, ge=0)
    equity: float | None = Field(default=None, ge=0)


class BalanceTotal(BaseModel):
    currency: str
    equity: float


class BalanceList(BaseModel):
    items: list[BalanceOut]
    totals: list[BalanceTotal]
    updated_at: datetime | None = None


class PositionIn(StrictModel):
    platform_id: str
    environment: Environment
    symbol: str = Field(min_length=2, max_length=40)
    side: Side
    quantity: float = Field(gt=0)
    entry_price: float = Field(gt=0)
    mark_price: float | None = Field(default=None, gt=0)
    strategy: Strategy = "manual"
    external_id: str | None = Field(default=None, max_length=120)
    opened_at: datetime | None = None

    @field_validator("opened_at")
    @classmethod
    def _opened(cls, value: datetime | None) -> datetime | None:
        return _ensure_utc(value)


class PositionPatch(StrictModel):
    mark_price: float = Field(gt=0)
    quantity: float | None = Field(default=None, gt=0)


class PositionOut(BaseModel):
    id: uuid.UUID
    platform_id: str
    environment: Environment
    symbol: str
    side: Side
    quantity: float
    entry_price: float
    mark_price: float
    unrealized_pnl: float
    pnl_pct: float
    strategy: str
    status: str
    external_id: str | None
    opened_at: datetime


class TradeIn(StrictModel):
    platform_id: str
    environment: Environment
    symbol: str = Field(min_length=2, max_length=40)
    side: Side
    quantity: float = Field(gt=0)
    entry_price: float = Field(gt=0)
    exit_price: float = Field(gt=0)
    fees: float = Field(default=0.0, ge=0)
    strategy: Strategy = "manual"
    external_id: str | None = Field(default=None, max_length=120)
    opened_at: datetime
    closed_at: datetime

    @field_validator("opened_at", "closed_at")
    @classmethod
    def _times(cls, value: datetime) -> datetime:
        return _ensure_utc(value)

    @model_validator(mode="after")
    def _order(self) -> "TradeIn":
        if self.closed_at < self.opened_at:
            raise ValueError("closed_at must not be before opened_at")
        return self


class TradeOut(BaseModel):
    id: uuid.UUID
    platform_id: str
    environment: Environment
    symbol: str
    side: Side
    quantity: float
    entry_price: float
    exit_price: float
    realized_pnl: float
    fees: float
    strategy: str
    external_id: str | None
    opened_at: datetime
    closed_at: datetime


class SummaryRow(BaseModel):
    platform_id: str
    platform_name: str
    environment: Environment
    capital: float
    take_profit: float
    stop_loss: float
    realized_pnl: float
    fees: float
    trades: int
    win_rate: float


class SummaryTotals(BaseModel):
    capital: float
    take_profit: float
    stop_loss: float
    realized_pnl: float
    fees: float
    trades: int


class SummaryOut(BaseModel):
    granularity: Literal["daily", "monthly"]
    period_start: datetime
    period_end: datetime
    platforms: list[SummaryRow]
    totals: SummaryTotals


class OverviewPlatform(BaseModel):
    platform_id: str
    name: str
    kind: Literal["crypto", "forex"]
    environments: list[Environment]
    equity: float
    open_positions: int
    unrealized_pnl: float
    bot_enabled: bool
    ai_enabled: bool


class OverviewOut(BaseModel):
    generated_at: datetime
    balances_total: float
    open_positions: int
    unrealized_pnl: float
    platforms: list[OverviewPlatform]
    positions: list[PositionOut]


class NewsOut(BaseModel):
    id: uuid.UUID
    platform_id: str | None
    source: str
    title: str
    url: str
    summary: str | None
    published_at: datetime


class NewsSource(BaseModel):
    name: str
    platform_id: str | None
    url: str


class NewsSyncSourceResult(BaseModel):
    source: str
    url: str
    fetched: int
    inserted: int
    error: str | None = None


class NewsSyncResult(BaseModel):
    sources: list[NewsSyncSourceResult]
    inserted: int


class SettingsIn(StrictModel):
    ai_provider: AIProvider | None = None
    ai_model: str | None = Field(default=None, min_length=2, max_length=80)
    ai_auto_model: bool | None = None
    ai_api_key: str | None = Field(default=None, min_length=8, max_length=512)


class SettingsOut(BaseModel):
    ai_provider: str
    ai_model: str
    ai_model_source: str = "manual"
    ai_key_hint: str | None
    ai_key_set: bool
    updated_at: datetime


class AIModelOption(BaseModel):
    id: str
    label: str


class AIModelCatalogOut(BaseModel):
    provider: str
    models: list[AIModelOption]
    recommended: str
    fetched_at: datetime


class AIModelDetectIn(StrictModel):
    ai_provider: AIProvider | None = None
    ai_api_key: str | None = Field(default=None, min_length=8, max_length=512)
    ai_base_url: str | None = Field(default=None, max_length=300)


class BotOut(BaseModel):
    platform_id: str
    environment: Environment
    enabled: bool
    ai_enabled: bool
    shadow: bool = False
    strategy: str
    updated_at: datetime | None = None


class BotPatch(StrictModel):
    enabled: bool | None = None
    ai_enabled: bool | None = None
    shadow: bool | None = None
    strategy: Strategy | None = None
    environment: Environment | None = None


class BotKillOut(BaseModel):
    status: str = "killed"
    disabled: int
    remaining_enabled: int


class MessageOut(BaseModel):
    status: Literal["ok"]
    detail: str | None = None


# ------------------------------------------------------------------ hybrid brain
class BrainAnalyzeIn(StrictModel):
    platform_id: str = Field(min_length=2, max_length=40)
    symbol: str = Field(min_length=2, max_length=40)
    timeframe: Literal["1m", "5m", "15m", "1h", "4h", "1d"] = "1h"
    environment: Environment = "paper"
    bars: int = Field(default=400, ge=300, le=5000)
    execute: bool = False
    gate: bool = False


class BrainDecisionOut(BaseModel):
    action: Literal["BUY", "SELL", "WAIT"]
    symbol: str
    sl_price: float
    tp_price: float
    reason: str


class BrainUsageOut(BaseModel):
    provider: str
    model: str
    prompt_tokens: int
    completion_tokens: int
    cost_usd: float
    latency_ms: int
    attempts: int


class BrainAnalyzeOut(BaseModel):
    run_id: str
    symbol: str
    timeframe: str
    environment: Environment
    ml: dict | None = None
    ml_note: str | None = None
    decision: BrainDecisionOut
    risk_problems: list[str]
    executed: bool
    order: dict | None = None
    gated: bool = False
    usage: BrainUsageOut
    account: dict
    guardrails: dict


class RiskPauseOut(BaseModel):
    platform_id: str
    environment: str
    paused_until: datetime
    loss_pct: float
    reason: str


class GuardrailsOut(BaseModel):
    version: str
    max_risk_per_trade_pct: float
    daily_drawdown_limit_pct: float
    require_stop_loss: bool
    editable_at_runtime: bool
    source: str
    rules: list[dict]
    pauses: list[RiskPauseOut]


class BrainTrainIn(StrictModel):
    platform_id: str = Field(min_length=2, max_length=40)
    symbol: str = Field(min_length=2, max_length=40)
    timeframe: Literal["1m", "5m", "15m", "1h", "4h", "1d"] = "1h"
    years: float = Field(default=4.0, ge=0.25, le=10)
    horizon: int = Field(default=5, ge=1, le=50)
    market: Literal["spot", "futures"] = "spot"


class BrainTrainOut(BaseModel):
    symbol: str
    timeframe: str
    horizon: int
    rows: int
    features: int
    base_rate: float
    metrics: dict
    folds: list[dict]
    model_path: str
    model_version: str
    trained_at: str
    top_features: list[dict]
    train_fraction: float
    accepted: bool
    metrics_path: str
    candles: int
    data_from: str
    data_to: str
    platform: str


class BrainRunOut(BaseModel):
    id: uuid.UUID
    platform_id: str
    environment: str
    symbol: str
    timeframe: str
    provider: str | None
    model: str | None
    prompt_version: str | None
    prompt_hash: str | None = None
    action: str | None
    status: str
    error: str | None
    ml: dict | None = None
    response: dict
    prompt_tokens: int
    completion_tokens: int
    cost_usd: float
    latency_ms: int
    executed: bool
    order: dict = {}
    created_at: datetime


class StrategyOut(BaseModel):
    name: str
    label: str
    description: str
    timeframe: str
    min_bars: int
    sl_atr: float
    tp_atr: float
    uses_llm: bool
    symbols: dict[str, list[str]]


class MarketTestOut(BaseModel):
    """Result of one real market-data probe against a platform's public feed."""

    platform_id: str
    kind: Literal["crypto", "forex"]
    symbol: str
    ok: bool
    price: float | None = None
    latency_ms: int
    checked_at: datetime
    error: str | None = None


class WorkerPassOut(BaseModel):
    id: str
    trigger: str
    started_at: datetime
    finished_at: datetime
    duration_ms: int
    bots: int
    orders: int
    closed: int
    errors: list[dict] = []
    summaries: list[dict] = []


class FeatureOut(BaseModel):
    key: str
    label: str
    group: str
    on: bool
    detail: str
    hint: str
    where: str | None = None
    link: str | None = None


class FeaturesOut(BaseModel):
    on_count: int
    off_count: int
    items: list[FeatureOut]
    generated_at: datetime


class WorkerStatusOut(BaseModel):
    """Whether the worker is producing passes, and what it will look at next."""

    last_pass: WorkerPassOut | None = None
    last_pass_age_seconds: float | None = None
    recent: bool
    enabled_bots: int
    ai_bots: int
    next_candle_seconds: float | None = None
    interval: int
    hint: str
