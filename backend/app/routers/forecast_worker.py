"""Private worker protocol. Authenticate and limit the body before parsing it."""

from datetime import date
import secrets

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, ValidationError
from sqlmodel.ext.asyncio.session import AsyncSession

from app.config import Settings, get_settings
from app.database import get_session
from app.services.tag_forecasting import (
    CLOSE, MAX_TAGS, ForecastConflict, closing_day, market_now, prepare_week,
    publication_open, save_batch,
)

router = APIRouter(prefix="/api/internal/tag-forecasts", include_in_schema=False)
HEADERS = {"Cache-Control": "no-store"}


def reject(status: int) -> HTTPException:
    return HTTPException(status, "Forecast worker request rejected", headers=HEADERS)


def authorize(request: Request, settings: Settings = Depends(get_settings)) -> Settings:
    if not settings.TIMESFM_EXTERNAL_ENABLED:
        raise reject(404)
    # Rely on the ASGI scheme, never a client-supplied forwarding header.
    if request.url.scheme != "https" or request.url.query:
        raise reject(400)
    expected = b"Bearer " + settings.FORECAST_WORKER_TOKEN.get_secret_value().encode()
    credentials = request.headers.getlist("authorization")
    if len(credentials) != 1 or not secrets.compare_digest(credentials[0].encode(), expected):
        raise reject(401)
    return settings


class Message(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Prepare(Message):
    retry: bool = False


class Prediction(Message):
    tag_id: int = Field(gt=0, le=2147483647)
    predicted_return_pct: FiniteFloat


class Submit(Message):
    as_of_date: date
    target_sessions: list[date] = Field(min_length=1, max_length=5)
    context_length: int = Field(ge=1, le=252)
    model_version: str = Field(min_length=1, max_length=200)
    digest: str = Field(pattern="^[0-9a-f]{64}$")
    predictions: list[Prediction] = Field(min_length=1, max_length=MAX_TAGS)


async def parse(request: Request, schema, limit: int):
    if request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
        raise reject(415)
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > limit:
            raise reject(413)
        body.extend(chunk)
    try:
        return schema.model_validate_json(body)
    except ValidationError:
        raise reject(422) from None


@router.post("/prepare")
async def prepare(request: Request, settings: Settings = Depends(authorize),
                  session: AsyncSession = Depends(get_session)):
    message = await parse(request, Prepare, 128)
    now = market_now()
    day = closing_day(now, message.retry)
    batch = await prepare_week(session, day, settings, settings.TIMESFM_MODEL_ID)
    if batch.target and not publication_open(day, batch.target, now):
        batch.series.clear()
        batch.status = "data_not_ready" if day == now.date() and now.time() < CLOSE else "non_final_session"
    if len(batch.series) > MAX_TAGS:
        raise reject(413)
    return JSONResponse(batch.payload(), headers=HEADERS)


@router.post("/submit")
async def submit(request: Request, settings: Settings = Depends(authorize),
                 session: AsyncSession = Depends(get_session)):
    message = await parse(request, Submit, 256 * 1024)
    predictions = {p.tag_id: p.predicted_return_pct for p in message.predictions}
    if len(predictions) != len(message.predictions):
        raise reject(422)
    now = market_now()
    day = closing_day(now, retry=True)
    if (message.as_of_date != day or message.model_version != settings.TIMESFM_MODEL_ID
            or message.context_length != settings.TIMESFM_CONTEXT_LENGTH
            or not publication_open(day, message.target_sessions, now)):
        raise reject(409)
    batch = await prepare_week(session, day, settings, settings.TIMESFM_MODEL_ID,
                               replay=set(predictions))
    if (batch.target != message.target_sessions or batch.status != "ready"
            or not secrets.compare_digest(batch.digest(), message.digest)):
        raise reject(409)
    try:
        inserted = await save_batch(session, batch, predictions)
        # Recheck after any wait on a concurrent insert, before committing.
        if not publication_open(day, batch.target, market_now()):
            raise ForecastConflict()
        await session.commit()
    except ForecastConflict:
        await session.rollback()
        raise reject(409) from None
    return JSONResponse({"inserted": inserted, "already_saved": len(predictions) - inserted},
                        headers=HEADERS)
