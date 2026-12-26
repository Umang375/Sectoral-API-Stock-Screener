"""Screener model — stores Chartlink scan configurations.

Each screener row represents a saved Chartlink scan formula (scan_clause).
The system runs active screeners daily at 6:30 PM IST to fetch matching stocks.

WHY a separate Screener table?
- You might run multiple screeners (e.g., "Volume Breakouts", "52-week Highs").
- Each screener produces different stock lists, so snapshots and tags need to
  know WHICH screener found them.
- The scan_clause is the raw Chartlink formula — keeping it in the DB means
  you can add/modify screeners without redeploying code.
"""

from datetime import date, datetime, timezone

from sqlmodel import JSON, Column, Field, SQLModel


class Screener(SQLModel, table=True):
    """A Chartlink screener configuration."""

    __tablename__ = "screeners"

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(max_length=255, description="Human-readable screener name")
    scan_clause: str = Field(description="Chartlink scan formula")
    is_active: bool = Field(default=True, description="Whether to run daily")
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class ScreenerRun(SQLModel, table=True):
    """One completed result per screen and session, including empty results."""

    __tablename__ = "screener_runs"

    screener_id: int = Field(foreign_key="screeners.id", primary_key=True)
    scan_date: date = Field(primary_key=True)
    stock_ids: list[int] = Field(sa_column=Column(JSON, nullable=False))


class BreakoutSession(SQLModel, table=True):
    """Daily exchange data and frozen master matches for the forward comparison."""

    __tablename__ = "breakout_sessions"
    day: date = Field(primary_key=True)
    quotes: dict = Field(sa_column=Column(JSON, nullable=False))
    signals: list[dict] | None = Field(default=None, sa_column=Column(JSON))
    results: dict = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))


class BreakoutAlignment(SQLModel, table=True):
    """Signal-day tag evidence. Outcomes stay in the original trial."""

    __tablename__ = "breakout_alignment"
    day: date = Field(primary_key=True)
    symbol: str = Field(primary_key=True, max_length=50)
    captured_utc: str = Field(max_length=40)
    early: bool
    strong: bool
    direction: str = Field(max_length=12)
    model: str = Field(max_length=200)
    tags: list[dict] = Field(sa_column=Column(JSON, nullable=False))
