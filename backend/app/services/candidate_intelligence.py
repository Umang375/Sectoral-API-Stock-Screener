"""Business logic for auditable screener confidence and forecast features."""

from dataclasses import dataclass
from datetime import date, timedelta
import logging

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.config import Settings, get_settings
from app.models.intelligence import (
    CandidateScore,
    MarketPrice,
    ScreenerSignal,
    SignalOutcome,
)
from app.models.stock import Stock
from app.services.history_fetcher import HistoryFetcher

logger = logging.getLogger(__name__)

FORECAST_HORIZONS: tuple[int, ...] = (1, 5, 20)


@dataclass(frozen=True)
class ScreenerPerformance:
    """Historical performance available *before* a candidate is scored."""

    sample_size: int
    positive_count: int
    mean_return_pct: float | None


def smoothed_probability(
    *, positive_count: int, sample_size: int, base_rate: float, prior_strength: int
) -> float:
    """Return a transparent beta-prior-smoothed hit-rate estimate."""
    if not 0 <= base_rate <= 1:
        raise ValueError("base_rate must be between 0 and 1")
    if sample_size < 0 or positive_count < 0 or positive_count > sample_size:
        raise ValueError("invalid historical outcome counts")
    if prior_strength < 0:
        raise ValueError("prior_strength cannot be negative")
    denominator = sample_size + prior_strength
    if denominator == 0:
        return base_rate
    return round((positive_count + base_rate * prior_strength) / denominator, 6)


def combine_probabilities(
    historical_probability: float, forecast_probability: float, forecast_weight: float
) -> float:
    """Blend a forecast only when an operator explicitly opts in to it."""
    if not 0 <= historical_probability <= 1 or not 0 <= forecast_probability <= 1:
        raise ValueError("probabilities must be between 0 and 1")
    if not 0 <= forecast_weight <= 1:
        raise ValueError("forecast_weight must be between 0 and 1")
    return round(
        historical_probability * (1 - forecast_weight) + forecast_probability * forecast_weight,
        6,
    )


class CandidateIntelligenceService:
    """Coordinates signals, prices, outcomes, and published scores."""

    def __init__(
        self,
        settings: Settings | None = None,
    ) -> None:
        self._settings = settings or get_settings()

    @property
    def settings(self) -> Settings:
        """Expose score configuration without leaking mutable service internals."""
        return self._settings

    async def upsert_market_price(
        self,
        session: AsyncSession,
        *,
        stock_id: int,
        price_date: date,
        close: float,
        volume: int | None,
        change_pct: float | None,
        source: str,
    ) -> MarketPrice:
        """Insert or refresh the canonical price for one stock/date."""
        stmt = select(MarketPrice).where(
            MarketPrice.stock_id == stock_id,
            MarketPrice.price_date == price_date,
        )
        result = await session.exec(stmt)
        price = result.first()
        if price:
            price.close = close
            price.volume = volume
            price.change_pct = change_pct
            price.source = source
        else:
            price = MarketPrice(
                stock_id=stock_id,
                price_date=price_date,
                close=close,
                volume=volume,
                change_pct=change_pct,
                source=source,
            )
            session.add(price)
        await session.flush()
        return price

    async def record_signal(
        self,
        session: AsyncSession,
        *,
        stock_id: int,
        screener_id: int,
        signal_date: date,
        reference_price: float,
        source_snapshot_id: int | None,
    ) -> tuple[ScreenerSignal, bool]:
        """Open a campaign or extend the currently active campaign.

        Returns ``(signal, created)``. The caller must invoke this only for an
        actual Chartink result, never for a price-history row.
        """
        stmt = (
            select(ScreenerSignal)
            .where(
                ScreenerSignal.stock_id == stock_id,
                ScreenerSignal.screener_id == screener_id,
            )
            .order_by(ScreenerSignal.last_seen_date.desc())
            .limit(1)
        )
        previous = (await session.exec(stmt)).first()
        if previous and (signal_date - previous.last_seen_date).days <= self._settings.SIGNAL_REENTRY_GAP_DAYS:
            previous.last_seen_date = signal_date
            previous.source_snapshot_id = source_snapshot_id
            session.add(previous)
            return previous, False

        signal = ScreenerSignal(
            stock_id=stock_id,
            screener_id=screener_id,
            source_snapshot_id=source_snapshot_id,
            signal_date=signal_date,
            last_seen_date=signal_date,
            reference_price=reference_price,
        )
        session.add(signal)
        await session.flush()
        return signal, True

    async def refresh_pending_market_prices(
        self, session: AsyncSession, *, as_of_date: date
    ) -> int:
        """Refresh recent signal stocks so outcomes exist after they leave a screen."""
        cutoff = as_of_date - timedelta(days=max(FORECAST_HORIZONS) * 3)
        stmt = (
            select(Stock.id, Stock.symbol)
            .join(ScreenerSignal, ScreenerSignal.stock_id == Stock.id)
            .where(ScreenerSignal.signal_date >= cutoff)
            .distinct()
            .limit(self._settings.MARKET_PRICE_REFRESH_BATCH_SIZE)
        )
        targets = list((await session.exec(stmt)).all())
        fetcher = HistoryFetcher()
        inserted = 0
        for stock_id, symbol in targets:
            try:
                inserted += await fetcher.backfill_stock(
                    stock_id=stock_id,
                    symbol=symbol,
                    session=session,
                    range_str="1mo",
                )
            except Exception:
                logger.exception("Candidate price refresh failed for %s", symbol)
        return inserted

    async def update_outcomes(
        self, session: AsyncSession, *, as_of_date: date
    ) -> int:
        """Materialize available fixed-horizon outcomes from canonical prices."""
        signals = list((await session.exec(select(ScreenerSignal))).all())
        created = 0
        for signal in signals:
            for horizon in FORECAST_HORIZONS:
                existing_stmt = select(SignalOutcome).where(
                    SignalOutcome.signal_id == signal.id,
                    SignalOutcome.horizon_trading_days == horizon,
                )
                if (await session.exec(existing_stmt)).first():
                    continue

                target_stmt = (
                    select(MarketPrice)
                    .where(
                        MarketPrice.stock_id == signal.stock_id,
                        MarketPrice.price_date > signal.signal_date,
                        MarketPrice.price_date <= as_of_date,
                    )
                    .order_by(MarketPrice.price_date.asc())
                    .offset(horizon - 1)
                    .limit(1)
                )
                target = (await session.exec(target_stmt)).first()
                if not target or signal.reference_price <= 0:
                    continue

                return_pct = round(
                    ((target.close - signal.reference_price) / signal.reference_price) * 100,
                    6,
                )
                session.add(
                    SignalOutcome(
                        signal_id=signal.id,
                        horizon_trading_days=horizon,
                        target_date=target.price_date,
                        exit_price=target.close,
                        return_pct=return_pct,
                        is_positive=return_pct > 0,
                    )
                )
                created += 1
        await session.flush()
        return created

    async def screener_performance(
        self,
        session: AsyncSession,
        *,
        screener_id: int,
        horizon: int,
        before_date: date,
    ) -> ScreenerPerformance:
        """Return only outcomes known before a score's as-of date."""
        stmt = (
            select(SignalOutcome.return_pct, SignalOutcome.is_positive)
            .join(ScreenerSignal, ScreenerSignal.id == SignalOutcome.signal_id)
            .where(
                ScreenerSignal.screener_id == screener_id,
                SignalOutcome.horizon_trading_days == horizon,
                SignalOutcome.target_date < before_date,
            )
        )
        rows = list((await session.exec(stmt)).all())
        sample_size = len(rows)
        positive_count = sum(1 for _, is_positive in rows if is_positive)
        mean_return = round(sum(return_pct for return_pct, _ in rows) / sample_size, 6) if rows else None
        return ScreenerPerformance(sample_size, positive_count, mean_return)

    async def score_active_signals(
        self, session: AsyncSession, *, as_of_date: date
    ) -> int:
        """Create one auditable score per active signal/horizon for the day."""
        stmt = select(ScreenerSignal).where(ScreenerSignal.last_seen_date == as_of_date)
        signals = list((await session.exec(stmt)).all())
        performance_cache: dict[tuple[int, int], ScreenerPerformance] = {}
        saved = 0

        for signal in signals:
            for horizon in FORECAST_HORIZONS:
                cache_key = (signal.screener_id, horizon)
                performance = performance_cache.get(cache_key)
                if performance is None:
                    performance = await self.screener_performance(
                        session,
                        screener_id=signal.screener_id,
                        horizon=horizon,
                        before_date=as_of_date,
                    )
                    performance_cache[cache_key] = performance

                historical_probability = smoothed_probability(
                    positive_count=performance.positive_count,
                    sample_size=performance.sample_size,
                    base_rate=self._settings.CONFIDENCE_BASE_RATE,
                    prior_strength=self._settings.CONFIDENCE_PRIOR_STRENGTH,
                )
                existing_stmt = select(CandidateScore).where(
                    CandidateScore.signal_id == signal.id,
                    CandidateScore.as_of_date == as_of_date,
                    CandidateScore.horizon_trading_days == horizon,
                )
                score = (await session.exec(existing_stmt)).first()
                if score is None:
                    score = CandidateScore(
                        signal_id=signal.id,
                        as_of_date=as_of_date,
                        horizon_trading_days=horizon,
                        historical_probability=historical_probability,
                        historical_sample_size=performance.sample_size,
                        forecast_id=None,
                        forecast_probability=None,
                        final_probability=historical_probability,
                        status="historical_only",
                    )
                    session.add(score)
                else:
                    score.historical_probability = historical_probability
                    score.historical_sample_size = performance.sample_size
                    score.forecast_id = None
                    score.forecast_probability = None
                    score.final_probability = historical_probability
                    score.status = "historical_only"
                    session.add(score)
                saved += 1
        await session.flush()
        return saved


def as_percentage(value: float | None) -> float | None:
    """Convert a probability into a rounded percentage for response schemas."""
    return round(value * 100, 2) if value is not None else None
