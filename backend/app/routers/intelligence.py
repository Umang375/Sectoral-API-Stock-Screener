"""Read APIs for transparent screener candidate intelligence."""

from datetime import date, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlmodel import func, select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.database import get_session
from app.models.intelligence import CandidateScore, ScreenerSignal, StockForecast
from app.models.screener import Screener
from app.models.stock import Stock
from app.schemas.intelligence import CandidateResponse, ScreenerPerformanceResponse
from app.services.candidate_intelligence import (
    CandidateIntelligenceService,
    as_percentage,
    smoothed_probability,
)

router = APIRouter(prefix="/api/intelligence", tags=["candidate intelligence"])


@router.get("/candidates", response_model=list[CandidateResponse])
async def list_candidates(
    session: AsyncSession = Depends(get_session),
    horizon: int = Query(5, ge=1, le=60, description="Forward trading-day horizon"),
    limit: int = Query(20, ge=1, le=100),
    as_of_date: date | None = Query(None),
) -> list[CandidateResponse]:
    """List the latest daily candidate scores, ranked by final probability."""
    if as_of_date is None:
        latest_stmt = select(func.max(CandidateScore.as_of_date)).where(
            CandidateScore.horizon_trading_days == horizon
        )
        as_of_date = (await session.exec(latest_stmt)).one()
    if as_of_date is None:
        return []

    stmt = (
        select(CandidateScore, ScreenerSignal, Stock, Screener, StockForecast)
        .join(ScreenerSignal, CandidateScore.signal_id == ScreenerSignal.id)
        .join(Stock, ScreenerSignal.stock_id == Stock.id)
        .join(Screener, ScreenerSignal.screener_id == Screener.id)
        .join(StockForecast, CandidateScore.forecast_id == StockForecast.id, isouter=True)
        .where(
            CandidateScore.as_of_date == as_of_date,
            CandidateScore.horizon_trading_days == horizon,
        )
        .order_by(CandidateScore.final_probability.desc(), Stock.symbol.asc())
        .limit(limit)
    )
    rows = list((await session.exec(stmt)).all())
    return [
        CandidateResponse(
            symbol=stock.symbol,
            name=stock.name,
            screener_id=screener.id,
            screener_name=screener.name,
            signal_date=signal.signal_date,
            horizon_trading_days=score.horizon_trading_days,
            historical_probability_pct=as_percentage(score.historical_probability) or 0,
            historical_sample_size=score.historical_sample_size,
            forecast_probability_pct=as_percentage(score.forecast_probability),
            predicted_return_pct=forecast.predicted_return_pct if forecast else None,
            q10_return_pct=forecast.q10_return_pct if forecast else None,
            q50_return_pct=forecast.q50_return_pct if forecast else None,
            q90_return_pct=forecast.q90_return_pct if forecast else None,
            final_probability_pct=as_percentage(score.final_probability) or 0,
            status=score.status,
        )
        for score, signal, stock, screener, forecast in rows
    ]


@router.get("/screeners/{screener_id}/performance", response_model=ScreenerPerformanceResponse)
async def get_screener_performance(
    screener_id: int,
    session: AsyncSession = Depends(get_session),
    horizon: int = Query(5, ge=1, le=60, description="Forward trading-day horizon"),
) -> ScreenerPerformanceResponse:
    """Show the evidence behind a screener's historical confidence."""
    screener = (await session.exec(select(Screener).where(Screener.id == screener_id))).first()
    if screener is None:
        raise HTTPException(status_code=404, detail="Screener not found")

    service = CandidateIntelligenceService()
    performance = await service.screener_performance(
        session,
        screener_id=screener_id,
        horizon=horizon,
        before_date=date.today() + timedelta(days=1),
    )
    settings = service.settings
    smoothed = smoothed_probability(
        positive_count=performance.positive_count,
        sample_size=performance.sample_size,
        base_rate=settings.CONFIDENCE_BASE_RATE,
        prior_strength=settings.CONFIDENCE_PRIOR_STRENGTH,
    )
    raw_hit_rate = (
        round(performance.positive_count / performance.sample_size * 100, 2)
        if performance.sample_size
        else None
    )
    return ScreenerPerformanceResponse(
        screener_id=screener_id,
        horizon_trading_days=horizon,
        sample_size=performance.sample_size,
        positive_count=performance.positive_count,
        raw_hit_rate_pct=raw_hit_rate,
        smoothed_probability_pct=as_percentage(smoothed) or 0,
        mean_return_pct=performance.mean_return_pct,
        methodology_note=(
            "Historical close-to-close outcomes from genuine screener signals; "
            "the smoothed rate is not a forecast or investment guarantee."
        ),
    )
