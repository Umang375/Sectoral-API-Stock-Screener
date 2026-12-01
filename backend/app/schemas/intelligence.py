"""Response schemas for screener confidence and forecast endpoints."""

from datetime import date

from pydantic import BaseModel


class CandidateResponse(BaseModel):
    """One current screener candidate with transparent score ingredients."""

    symbol: str
    name: str
    screener_id: int
    screener_name: str
    signal_date: date
    horizon_trading_days: int
    historical_probability_pct: float
    historical_sample_size: int
    forecast_probability_pct: float | None = None
    predicted_return_pct: float | None = None
    q10_return_pct: float | None = None
    q50_return_pct: float | None = None
    q90_return_pct: float | None = None
    final_probability_pct: float
    status: str


class ScreenerPerformanceResponse(BaseModel):
    """Historical evidence for one screener and holding horizon."""

    screener_id: int
    horizon_trading_days: int
    sample_size: int
    positive_count: int
    raw_hit_rate_pct: float | None = None
    smoothed_probability_pct: float
    mean_return_pct: float | None = None
    methodology_note: str
