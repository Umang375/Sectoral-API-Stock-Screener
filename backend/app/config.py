"""Application configuration via Pydantic Settings.

WHY Pydantic Settings?
- Validates env vars at startup — crashes fast on missing/wrong values instead of
  failing silently at runtime deep inside a request handler.
- Provides typed access so IDE auto-complete and mypy work out of the box.
- Supports .env files natively, keeping secrets out of source control.

The singleton pattern (lru_cache) ensures we parse the environment exactly once
and reuse the same Settings object across the entire process lifetime.
"""

from functools import lru_cache
import json
from typing import Annotated, Any

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    """Central configuration read from environment variables / .env file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        hide_input_in_errors=True,
    )

    # ── Core infrastructure ──────────────────────────────────────────────
    DATABASE_URL: str
    REDIS_URL: str = "redis://localhost:6379/0"
    GEMINI_API_KEY: str
    ENVIRONMENT: str = "development"
    CORS_ORIGINS: Annotated[list[str], NoDecode] = ["http://localhost:3000"]

    @field_validator("CORS_ORIGINS", mode="before")
    @classmethod
    def assemble_cors_origins(cls, v: Any) -> list[str]:
        """Parse CORS origins from a comma-separated string, JSON list, or list."""
        if isinstance(v, str):
            v = v.strip()
            if not v:
                return []
            if v.startswith("[") and v.endswith("]"):
                try:
                    parsed = json.loads(v)
                    if isinstance(parsed, list):
                        return [str(item).strip() for item in parsed if str(item).strip()]
                except json.JSONDecodeError:
                    pass
            return [item.strip() for item in v.split(",") if item.strip()]
        if isinstance(v, list):
            return [str(item).strip() for item in v if str(item).strip()]
        return v

    # ── Gemini LLM settings ──────────────────────────────────────────────
    # Using gemini-3.8-flash
    GEMINI_MODEL: str = "gemini-3.8-flash"
    GEMINI_RPM: int = 5  # requests per minute
    GEMINI_RPD: int = 20  # requests per day
    TAG_BATCH_SIZE: int = 30  # Number of stocks to send per Gemini API call

    # ── Chartlink scraper settings ───────────────────────────────────────
    CHARTLINK_BASE_URL: str = "https://chartink.com"
    CHARTLINK_DELAY_SECONDS: float = 2.0  # polite delay between scrapes

    # Accept legacy .env values. Price changes no longer trigger classification.
    TAG_CACHE_TTL_SECONDS: int = 604_800
    TAG_CHANGE_THRESHOLD: float = 0.05

    # ── Tag / snapshot lifecycle ─────────────────────────────────────────
    SNAPSHOT_RETENTION_DAYS: int = 365  # 1 year retention policy for daily snapshots and charts

    # ── Candidate intelligence ──────────────────────────────────────────
    # A stock must be absent this long before a new screener campaign is
    # counted. This prevents a daily repeat from inflating hit-rate evidence.
    SIGNAL_REENTRY_GAP_DAYS: int = 5
    CONFIDENCE_BASE_RATE: float = 0.5
    CONFIDENCE_PRIOR_STRENGTH: int = 20
    MARKET_PRICE_REFRESH_BATCH_SIZE: int = 100

    # TimesFM is intentionally opt-in. Loading a foundation model in the API
    # process has material memory and deployment implications, so production
    # must explicitly configure its forecast runtime before enabling it.
    TIMESFM_ENABLED: bool = False
    TIMESFM_EXTERNAL_ENABLED: bool = False
    FORECAST_WORKER_TOKEN: SecretStr = SecretStr("")
    TIMESFM_VERIFIED_CALENDAR_YEARS: str = ""
    TIMESFM_MODEL_ID: str = "google/timesfm-2.5-200m-pytorch"
    TIMESFM_CONTEXT_LENGTH: int = 252
    TIMESFM_MIN_CONTEXT: int = 20
    TIMESFM_MIN_CONTRIBUTORS: int = 3
    # Accept legacy .env files without enabling stock inference or blending.
    TIMESFM_EXPERIMENTAL_BLEND_ENABLED: bool = False
    TIMESFM_EXPERIMENTAL_BLEND_WEIGHT: float = 0.25

    def model_post_init(self, __context: object) -> None:
        """Fix DATABASE_URL scheme for Render compatibility.

        Render provides postgres:// but asyncpg requires postgresql+asyncpg://.
        This runs after Pydantic validates all fields.
        """
        if self.TIMESFM_EXTERNAL_ENABLED:
            if self.TIMESFM_ENABLED:
                raise ValueError("Enable only one TimesFM inference mode")
            token = self.FORECAST_WORKER_TOKEN.get_secret_value()
            if not (43 <= len(token) <= 256 and token.isascii() and token.isprintable()
                    and " " not in token and len(set(token)) >= 12):
                raise ValueError("Generate FORECAST_WORKER_TOKEN with at least 32 random bytes")
            if self.TIMESFM_CONTEXT_LENGTH > 252 or self.TIMESFM_MODEL_ID != "google/timesfm-2.5-200m-pytorch":
                raise ValueError("Unsupported external TimesFM configuration")
        if not 1 <= self.TIMESFM_MIN_CONTEXT <= self.TIMESFM_CONTEXT_LENGTH:
            raise ValueError("Invalid TimesFM context limits")
        if self.TIMESFM_MIN_CONTRIBUTORS < 1:
            raise ValueError("TimesFM requires a positive contributor count")
        if self.DATABASE_URL.startswith("postgres://"):
            object.__setattr__(
                self,
                "DATABASE_URL",
                self.DATABASE_URL.replace("postgres://", "postgresql+asyncpg://", 1),
            )
        elif self.DATABASE_URL.startswith("postgresql://"):
            object.__setattr__(
                self,
                "DATABASE_URL",
                self.DATABASE_URL.replace("postgresql://", "postgresql+asyncpg://", 1),
            )


@lru_cache
def get_settings() -> Settings:
    """Return a process-wide singleton Settings instance.

    Using @lru_cache so the .env file is read and validated exactly once;
    every subsequent call returns the cached object.
    """
    return Settings()  # type: ignore[call-arg]
