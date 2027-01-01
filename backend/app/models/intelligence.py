"""Models for auditable screener signals and candidate intelligence.

``DailySnapshot`` records what Chartink returned for a particular screener.
The models here deliberately keep three other concerns separate:

* ``MarketPrice`` is the canonical daily price history for a stock.
* ``ScreenerSignal`` records a genuine appearance in a screener campaign.
* forecasts and scores record what was known when a candidate was ranked.

Keeping those facts separate prevents a historical-price backfill from being
mistaken for a signal and lets us measure predictions without look-ahead bias.
"""

from datetime import date, datetime, timezone

from sqlalchemy import DateTime, UniqueConstraint
from sqlmodel import Field, SQLModel


def _utc_now() -> datetime:
    """Return a timezone-aware UTC timestamp required by SQLModel DateTime fields."""
    return datetime.now(timezone.utc)


class MarketPrice(SQLModel, table=True):
    """Canonical end-of-day market price, independent of any screener."""

    __tablename__ = "market_prices"
    __table_args__ = (
        UniqueConstraint("stock_id", "price_date", name="uq_market_price_stock_date"),
    )

    id: int | None = Field(default=None, primary_key=True)
    stock_id: int = Field(foreign_key="stocks.id", index=True)
    price_date: date = Field(index=True)
    close: float = Field(description="End-of-day close or screener reference price")
    volume: int | None = Field(default=None)
    change_pct: float | None = Field(default=None)
    source: str = Field(default="yahoo_finance", max_length=50)
    captured_at: datetime = Field(default_factory=_utc_now, sa_type=DateTime(timezone=True))


class ScreenerSignal(SQLModel, table=True):
    """One entry campaign created by a real screener appearance.

    ``last_seen_date`` advances while a stock remains in the screener. A new
    campaign is opened only after the configured re-entry gap, avoiding the
    error of treating consecutive daily appearances as independent trades.
    """

    __tablename__ = "screener_signals"
    __table_args__ = (
        UniqueConstraint(
            "stock_id", "screener_id", "signal_date", name="uq_screener_signal_entry"
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    stock_id: int = Field(foreign_key="stocks.id", index=True)
    screener_id: int = Field(foreign_key="screeners.id", index=True)
    source_snapshot_id: int | None = Field(
        default=None,
        foreign_key="daily_snapshots.id",
        ondelete="SET NULL",
        index=True,
    )
    signal_date: date = Field(index=True)
    last_seen_date: date = Field(index=True)
    reference_price: float = Field(description="Price visible when the signal was created")
    created_at: datetime = Field(default_factory=_utc_now)


class SignalOutcome(SQLModel, table=True):
    """Observed price outcome for a signal at a fixed trading-day horizon."""

    __tablename__ = "signal_outcomes"
    __table_args__ = (
        UniqueConstraint(
            "signal_id", "horizon_trading_days", name="uq_signal_outcome_horizon"
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    signal_id: int = Field(foreign_key="screener_signals.id", index=True)
    horizon_trading_days: int = Field(index=True)
    target_date: date = Field(index=True)
    exit_price: float
    return_pct: float
    is_positive: bool
    benchmark_return_pct: float | None = Field(default=None)
    calculated_at: datetime = Field(default_factory=_utc_now)


class StockForecast(SQLModel, table=True):
    """A versioned TimesFM (or future provider) forecast for one stock."""

    __tablename__ = "stock_forecasts"
    __table_args__ = (
        UniqueConstraint(
            "stock_id",
            "as_of_date",
            "horizon_trading_days",
            "model_name",
            "model_version",
            name="uq_stock_forecast_version",
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    stock_id: int = Field(foreign_key="stocks.id", index=True)
    as_of_date: date = Field(index=True)
    horizon_trading_days: int = Field(index=True)
    model_name: str = Field(max_length=100)
    model_version: str = Field(max_length=200)
    predicted_return_pct: float
    q10_return_pct: float | None = Field(default=None)
    q50_return_pct: float | None = Field(default=None)
    q90_return_pct: float | None = Field(default=None)
    created_at: datetime = Field(default_factory=_utc_now)


class TagForecast(SQLModel, table=True):
    """One immutable next-week forecast per tag and model version."""

    __tablename__ = "tag_forecasts"
    __table_args__ = (
        UniqueConstraint("tag_id", "week_start", "model_version", name="uq_tag_forecast_week"),
    )

    id: int | None = Field(default=None, primary_key=True)
    tag_id: int = Field(foreign_key="tags.id", index=True)
    as_of_date: date
    week_start: date = Field(index=True)
    week_end: date
    sessions: int
    observations: int
    model_version: str = Field(max_length=200)
    predicted_return_pct: float


class CandidateScore(SQLModel, table=True):
    """A published, reproducible candidate score for a signal and date."""

    __tablename__ = "candidate_scores"
    __table_args__ = (
        UniqueConstraint(
            "signal_id", "as_of_date", "horizon_trading_days", name="uq_candidate_score_date"
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    signal_id: int = Field(foreign_key="screener_signals.id", index=True)
    forecast_id: int | None = Field(default=None, foreign_key="stock_forecasts.id", index=True)
    as_of_date: date = Field(index=True)
    horizon_trading_days: int = Field(index=True)
    historical_probability: float = Field(
        description="Smoothed historical positive-return rate for this screener"
    )
    historical_sample_size: int
    forecast_probability: float | None = Field(default=None)
    final_probability: float = Field(
        description="Calibrated probability when available; otherwise historical only"
    )
    status: str = Field(
        default="historical_only",
        max_length=50,
        description="historical_only, forecast_unvalidated, or experimental_blend",
    )
    created_at: datetime = Field(default_factory=_utc_now)
