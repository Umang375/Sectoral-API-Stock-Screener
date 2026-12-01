# Sectoral API

Stock screener tag & returns tracker for Indian equities.

Scrapes Chartlink screeners daily, auto-tags stocks with Gemini AI,
and computes weekly returns by stock and sector tag.

## Quick Start (Local Development)

### Prerequisites

- Python 3.12+
- PostgreSQL 15+
- Redis 7+
- Gemini API key ([get one here](https://aistudio.google.com/apikey))

### 1. Clone & Install

```bash
cd backend
python -m venv venv
venv\Scripts\activate       # Windows
# source venv/bin/activate  # macOS/Linux
pip install -r requirements.txt
```

### 2. Configure Environment

```bash
cp .env.example .env
# Edit .env with your actual values:
#   DATABASE_URL=postgresql+asyncpg://user:pass@localhost:5432/sectoral_db
#   REDIS_URL=redis://localhost:6379/0
#   GEMINI_API_KEY=your_key_here
```

### 3. Create the Database

```bash
createdb sectoral_db        # or use pgAdmin / DBeaver
```

### 4. Run Migrations

```bash
# Bootstrap the legacy SQLModel base schema, then apply versioned migrations:
python -c "import asyncio; from app.database import init_db; asyncio.run(init_db())"
alembic upgrade head
```

### 5. Start the Server

```bash
uvicorn app.main:app --reload --port 8000
```

Visit:
- API docs: http://localhost:8000/docs
- Health check: http://localhost:8000/api/health

### 6. Add Your First Screener

```bash
curl -X POST http://localhost:8000/api/screeners \
  -H "Content-Type: application/json" \
  -d '{"name": "Volume Breakouts", "scan_clause": "( {cash} ( latest close > latest sma( close, 200 ) ) )"}'
```

### 7. Run the Smoke Test

```bash
python smoke_test.py
```

## Candidate Intelligence

Candidate intelligence keeps screener evidence, daily prices, forecasts, and
published scores separate so a historical Yahoo price cannot be mistaken for a
real Chartink selection.

After applying the migration to an existing database, seed its legacy data once:

```bash
python -m app.scripts.backfill_candidate_intelligence --dry-run
python -m app.scripts.backfill_candidate_intelligence
```

The daily flow is:

```text
6:30 PM: run active screeners → record real signals and reference prices
7:00 PM: refresh follow-up prices → calculate outcomes → score candidates
```

The default score is a beta-prior-smoothed historical hit rate for 1, 5, and 20
trading-day horizons. It is an evidence measure, not a price promise.

### Optional TimesFM forecasts

The API starts with TimesFM disabled. To run TimesFM 2.5 in a suitably provisioned
forecast worker, install the optional dependencies and configure the environment:

```bash
pip install -r requirements-timesfm.txt
# Set TIMESFM_ENABLED=true only after the worker runtime is prepared.
```

TimesFM forecasts are stored with model/version/quantile metadata. They do not
change the published probability unless `TIMESFM_EXPERIMENTAL_BLEND_ENABLED=true`;
production should replace this temporary blend with an out-of-sample calibrated
model. See the TimesFM weight licence before selecting a production deployment.

Useful endpoints:

- `GET /api/intelligence/candidates?horizon=5`
- `GET /api/intelligence/screeners/{id}/performance?horizon=5`

## Deploy to Render

1. Push this repo to GitHub.
2. Go to [Render Blueprints](https://dashboard.render.com/blueprints).
3. Click **New Blueprint Instance** and connect your repo.
4. Render reads `render.yaml` and creates everything (web service + PostgreSQL + Redis).
5. Set `GEMINI_API_KEY` in the Render dashboard (Environment → Secret).

## API Documentation

Once running, interactive API docs are at `/docs` (Swagger UI) or `/redoc`.

See [Sectoral_API_Documentation.md](./Sectoral_API_Documentation.md) for the full technical spec.

## Architecture

```
backend/app/
├── config.py           # Pydantic Settings (env-driven)
├── database.py         # Async SQLAlchemy engine
├── redis_client.py     # Async Redis singleton
├── main.py             # FastAPI app + lifespan
├── models/             # SQLModel database models
├── schemas/            # Pydantic response schemas
├── routers/            # HTTP endpoints (thin)
├── services/           # Business logic (thick)
│   ├── chartlink_scraper.py   # POST simulation + CSV fallback
│   ├── gemini_tagger.py       # Cache-aside tagging
│   ├── candidate_intelligence.py # Signals, outcomes, confidence scores
│   ├── forecasting.py         # Optional TimesFM provider adapter
│   ├── returns_calculator.py  # Weekly batch computation
│   ├── scheduler.py           # APScheduler cron jobs
│   └── webhook_handler.py     # Intraday alert handler
└── utils/
    ├── rate_limiter.py        # Token-bucket for Gemini
    └── logging_config.py      # Structured logging
```

## License

Private — not licensed for redistribution.
