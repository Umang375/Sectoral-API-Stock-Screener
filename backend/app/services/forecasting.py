"""Optional, provider-neutral time-series forecasts for tag returns.

The application can run its historical-confidence product without a model.
TimesFM is deliberately an opt-in provider because model loading is expensive
and its deployment/license choice belongs to infrastructure configuration, not
to the web request path.
"""

import asyncio
from dataclasses import dataclass
import math
from statistics import NormalDist
from typing import Protocol


class ProviderSettings(Protocol):
    TIMESFM_MODEL_ID: str
    TIMESFM_CONTEXT_LENGTH: int


class LocalSettings(ProviderSettings, Protocol):
    TIMESFM_ENABLED: bool


class ForecastUnavailable(RuntimeError):
    """Raised when an enabled forecast provider cannot produce a forecast."""


@dataclass(frozen=True)
class ForecastEstimate:
    """Cumulative return estimate for a trading-day horizon."""

    horizon_trading_days: int
    predicted_return_pct: float
    q10_return_pct: float | None = None
    q50_return_pct: float | None = None
    q90_return_pct: float | None = None

    @property
    def direction_probability(self) -> float | None:
        """Approximate P(cumulative return > 0) from a forecast interval.

        This is an *uncalibrated model feature*, never a user-facing guarantee.
        This diagnostic is never blended into individual stock scores.
        """
        if self.q10_return_pct is None or self.q50_return_pct is None or self.q90_return_pct is None:
            return None
        spread = self.q90_return_pct - self.q10_return_pct
        if spread <= 0:
            return 1.0 if self.q50_return_pct > 0 else 0.0
        # Approximate a normal standard deviation from the 10th/90th quantiles.
        stddev = spread / (2 * 1.2815515655446004)
        return round(1 - NormalDist(mu=self.q50_return_pct, sigma=stddev).cdf(0), 6)


class ForecastProvider(Protocol):
    """A batch-friendly interface for daily log-return forecasts."""

    model_name: str
    model_version: str

    async def forecast_returns(
        self, daily_log_returns: list[float], horizons: tuple[int, ...]
    ) -> dict[int, ForecastEstimate]: ...


class DisabledForecastProvider:
    """Default provider: preserve the historical-confidence-only product."""

    model_name = "disabled"
    model_version = "disabled"

    async def forecast_returns(
        self, daily_log_returns: list[float], horizons: tuple[int, ...]
    ) -> dict[int, ForecastEstimate]:
        return {}


class TimesFMForecastProvider:
    """Lazy TimesFM 2.5 adapter shared by local and external workers.

    The adapter predicts daily log returns, then compounds them into the
    requested horizons. Quantile paths are aggregated as an interval proxy and
    must be calibrated against realised outcomes before influencing a published
    probability.
    """

    model_name = "timesfm"

    def __init__(self, settings: ProviderSettings) -> None:
        self._settings = settings
        self.model_version = settings.TIMESFM_MODEL_ID
        self._model: object | None = None

    async def forecast_returns(
        self, daily_log_returns: list[float], horizons: tuple[int, ...]
    ) -> dict[int, ForecastEstimate]:
        if not daily_log_returns:
            return {}
        return await asyncio.to_thread(
            self._forecast_sync, daily_log_returns, tuple(sorted(set(horizons)))
        )

    def _forecast_sync(
        self, daily_log_returns: list[float], horizons: tuple[int, ...]
    ) -> dict[int, ForecastEstimate]:
        try:
            import numpy as np
            import timesfm
        except ImportError as exc:  # pragma: no cover - optional production dependency
            raise ForecastUnavailable(
                "TimesFM is enabled but not installed. Install backend/requirements-timesfm.txt "
                "in the forecast worker image."
            ) from exc

        horizon = max(horizons)
        if self._model is None:
            model = timesfm.TimesFM_2p5_200M_torch.from_pretrained(
                self._settings.TIMESFM_MODEL_ID, torch_compile=False
            )
            model.compile(
                timesfm.ForecastConfig(
                    max_context=self._settings.TIMESFM_CONTEXT_LENGTH,
                    max_horizon=max(5, horizon),
                    normalize_inputs=True,
                    infer_is_positive=False,
                    fix_quantile_crossing=True,
                )
            )
            self._model = model

        context = np.asarray(
            daily_log_returns[-self._settings.TIMESFM_CONTEXT_LENGTH :], dtype=float
        )
        point, quantiles = self._model.forecast(horizon=horizon, inputs=[context])

        if point.shape[1] < horizon or quantiles.shape[1] < horizon:
            raise ForecastUnavailable("Incomplete forecast horizon")
        estimates: dict[int, ForecastEstimate] = {}
        for requested_horizon in horizons:
            estimates[requested_horizon] = ForecastEstimate(
                horizon_trading_days=requested_horizon,
                predicted_return_pct=_compound_log_returns(point[0, : requested_horizon]),
                # Aggregated marginal quantiles are useful uncertainty features,
                # not mathematically exact joint-horizon confidence intervals.
                q10_return_pct=_compound_log_returns(quantiles[0, : requested_horizon, 1]),
                q50_return_pct=_compound_log_returns(quantiles[0, : requested_horizon, 5]),
                q90_return_pct=_compound_log_returns(quantiles[0, : requested_horizon, 9]),
            )
        return estimates


def _compound_log_returns(values: object) -> float:
    """Convert a sequence of log returns to a cumulative percent return."""
    total = sum(float(value) for value in values)
    return round((math.exp(total) - 1) * 100, 6)


def get_forecast_provider(settings: LocalSettings) -> ForecastProvider:
    """Return an explicitly configured provider; default safely disables ML."""
    if settings.TIMESFM_ENABLED:
        return TimesFMForecastProvider(settings)
    return DisabledForecastProvider()

async def predict_batch(provider: ForecastProvider, series: dict[int, list[float]],
                        horizon: int) -> dict[int, float]:
    """Never return a partial batch. Inputs are already daily log returns."""
    predictions = {}
    for tag_id, context in series.items():
        estimate = (await provider.forecast_returns(context, (horizon,))).get(horizon)
        if (not estimate or estimate.horizon_trading_days != horizon
                or not math.isfinite(estimate.predicted_return_pct)):
            raise ForecastUnavailable("Missing or invalid forecast")
        predictions[tag_id] = estimate.predicted_return_pct
    return predictions
