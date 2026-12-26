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

### Sector master and tag management

The 80 predefined sectors are the master list. Diversified / Others is a
fallback. Specific tags can span sectors through their member stocks.
At startup and after daily ingestion, unambiguous master matches are assigned
locally. Open `/tags/manage` to review coverage, spelling suggestions, merged
labels and inactivity. The page is read-only. The management API
`GET /api/tags/management/catalog` loads counts without price history.

`GET /api/tags` defaults to Active (3+ tracked stocks). Use `?status=All` for
the entire catalog. Emerging tags have 1–2 stocks. For empty tags we record
the first day observed empty, mark them Dormant after 30 days and Archived
after 90. Automatic archives reactivate when stocks return. Manual archives
stay hidden until restored. No tag or assignment is deleted.

Run review commands from `backend` with database access. Each command previews
the resulting counts and rolls back unless you append `--apply`. A merge
combines current memberships, deduplicating stocks and using the earliest
assignment date. It retains source history and can be reversed with restore.
Future analytics use the combined membership. Previously saved forecasts stay
under the original tag IDs.

```sh
python -m app.scripts.manage_tags merge "source label" "target label"
python -m app.scripts.manage_tags archive "source label"
python -m app.scripts.manage_tags restore "source label"
```

### Gemini free tier

The Sector Momentum project limits verified in [AI Studio](https://aistudio.google.com/rate-limit)
for Gemini 3.8 Flash were 5 requests per minute, 250,000 input tokens per
minute and 20 requests per day. The scheduler, manual runs and backfill share
one Redis counter. All instances must use the same persistent Redis database.
`GEMINI_RPM` and `GEMINI_RPD` can lower the limits, including zero to pause.
Quota is reserved before each request and resets at midnight Pacific time.
Prompts are capped at 40,000 UTF-8 bytes with up to 30 stocks per batch.
The app cannot count usage from unrelated clients or a lost Redis counter.
A provider 429 pauses tagging for the rest of that Pacific day. A Redis
failure skips requests. There are no automatic SDK retries.

Existing sector assignments are reused across screeners and price moves.
If a stock has specific tags, classification preserves them. Otherwise the
tagger prefers up to three existing labels and accepts at most one new label
when none fit. Missing or invalid classifications remain eligible for retry.
Preview missing sectors with `python -m app.scripts.backfill_sectors --dry-run`.
Omit `--dry-run` to classify active stocks within the same quota. Use `--all`
only for an intentional reclassification.

### Breakout forward comparison

The dashboard's Breakouts tab uses screener 1 as the unchanged master.
The trial starts 28 December 2026 and takes 40 exchange sessions. The
preceding session is preview only. Missing runs are left as gaps. The
20 earlier sessions supply price and volume history for the preview.

At 20:10 and 22:10 IST on weekdays, the existing scheduler fetches missing
NSE files and catches up unresolved dates. PostgreSQL table
`breakout_sessions` stores each day's quotes, frozen matches and results.
An absent signals value means no completed observation. An empty list means
a completed scan with no matches. Run `python -m app.services.breakouts`
from the backend directory to retry missing data without replacing results.

Early requires a close above the previous 10 closes and volume above 1.5
times the previous 20-session mean. Strong requires a 20-session high and
volume above twice the same mean. A stock can qualify for both. All three
groups require valid 20-session history. TimesFM is independent of this test.

Gross returns use the next session's close as entry, then 1, 5 and 20
sessions to exit. The final 21 sessions collect outcomes only. Returns
and win rates are averaged within each scan and then across dates with
observations. Differences compare only matched dates. The dashboard API
exposes the summary in the `breakouts` field of `/api/dashboard/activity`.

### Signal-day TimesFM evidence

An independent job at 20:25, 22:25 and 23:25 IST captures only that day's
frozen Early and Strong matches within the 40-session trial. The first
successful transaction wins. Late historical signals are never given a
forecast retrospectively. A missed capture is absent from the table.
An observed stock with no applicable forecast is marked uncovered.

`breakout_alignment` holds one row per day and symbol with both group flags,
dated tag assignments, tag representation now and five completed scans
earlier, and available current-week forecasts. Only forecasts issued before
the signal date with a target week containing that date are included.
Direction reflects the signs of covered tags only. Opposing signs or a mix
of zero and nonzero are mixed. All-zero estimates are flat. The tag forecast
describes the entire exchange week, not the stock's future holding period.

Use `breakout_alignment_review` for the same rows joined to the original
1-, 5- and 20-session outcomes. Null returns are unavailable or pending.
The preview is excluded. Neither the master nor either breakout rule reads
from this table. No model runs are triggered by this job.

### Weekly tag forecasts

Stock scores remain historical. TimesFM 2.5 200M estimates the cumulative
return of each eligible tag for the next exchange week. It uses up to 252
consecutive daily equal-weight returns. Defaults require 20 sessions and
three distinct contributors per day. Duplicate quotes, pre-assignment prices
and placeholders are excluded. Missing sessions break the series. Estimates
with 20–59 observations show **Short history**. This measures coverage only.
Legacy memberships and prices may be incomplete. Actuals require every
session in the target week.

At 19:15 and 19:35 IST on trading days, the API checks active stocks across
the minimum history window (20 sessions by default). For each incomplete
date it downloads one NSE full bhavcopy, matches exact equity symbols and
fills gaps in `market_prices`. The job preserves valid prices and never
creates screener hits. Daily tag returns and TimesFM both use the latest
valid snapshot per stock and day, with market prices filling gaps. A
missing quote stays missing if the file is unavailable or ambiguous.

From the backend directory, preview a bounded repair with
`python -m scripts.repair_prices --start 2026-12-02 --end 2026-12-09`.
Add `--apply` to commit each session and recalculate its daily tag returns.
Check **Tag management → Forecast eligibility** for the last weekly cutoff.
Rerunning within the publication window adds newly eligible tags and
preserves previously published forecasts.

Both modes default off. Use exactly one when enabling forecasts.

- **External on EC2** — set `TIMESFM_EXTERNAL_ENABLED=true` only after the
  checks below. Production Compose forces `TIMESFM_ENABLED=false`.
  The API prepares inputs and stores forecasts. The ephemeral Linux runner
  receives numeric tag IDs and daily log returns. It has no database, Redis,
  SSH or Gemini credentials. The API image uses only `requirements.txt`.
- **Local on a separate capable host** — install `requirements-timesfm.txt`
  with a compatible Torch build and set only `TIMESFM_ENABLED=true`.
  The existing 19:30 IST scheduler uses the same preparation and persistence
  functions. Do not install the ML stack on the EC2 micro.

#### Before enabling the GitHub worker

1. Check the account's included Actions minutes and current usage across all
   repositories and workflows. Keep paid overage disabled or configure a
   [blocking Actions budget](https://docs.github.com/en/billing/how-tos/set-up-budgets)
   where supported. Alerts alone do not block spending. No monthly cost
   estimate is available until real runs are measured.
2. Deploy the API first with both switches off. From the repo root, the
   production command is `docker compose --env-file .env.prod -f docker-compose.prod.yml up -d --build api`.
   The image boots with `alembic upgrade head`. Check `alembic current`
   against `alembic heads` inside the API container. This change uses the
   existing `tag_forecasts` table and `uq_tag_forecast_week`, introduced in
   `20261221_01`. The current head is `20261221_02`. Confirm the unique
   constraint exists on tag ID, target week start and model version.
3. Verify the cached equity holidays in `market_holidays` for the source and
   target weeks against the exchange calendar. The bundled seed includes
   [NSE regular trading holidays through 2027](https://nsearchives.nseindia.com/content/circulars/CMTR78111.pdf).
   Startup inserts missing dates without overwriting existing records.
   Special Muhurat sessions are outside the regular trading calendar.
   A missing or partial year stops the worker. For new or corrected years,
   load and check the full year, then set `TIMESFM_VERIFIED_CALENDAR_YEARS`
   to the verified comma-separated years and refresh the API cache by
   restarting the service. A year with no loaded holidays still fails.
   Recheck around New Year and after exchange notices.
4. Verify a trusted HTTPS origin with a valid certificate. A Docker
   port mapping provides no TLS. For a host reverse proxy, set
   `API_BIND_ADDRESS=127.0.0.1` in the Compose env file and restrict direct
   access to port 8000. Set `FORWARDED_ALLOW_IPS` to the exact trusted proxy
   address seen by Uvicorn. Never trust every source. Have the proxy replace
   client forwarding headers, pass the HTTPS scheme and Authorization,
   and disable caching and body or header logging for the internal paths.
   Keep PostgreSQL and Redis private. From outside EC2 verify `GET /api/health`
   over HTTPS without redirects. An unauthenticated POST to the exact
   prepare route should yield 404 while disabled and 401 after enablement.
   Never send a token to test an unknown host or an HTTP endpoint.
   See the single-port option below for a dedicated private issuer.
5. Protect the repository default branch and restrict the
   [GitHub environment](https://docs.github.com/en/actions/reference/workflows-and-actions/deployments-and-environments)
   `timesfm-production` to that branch only. Check that the account and
   repository support those controls before provisioning credentials.
   Set its `FORECAST_API_URL` variable to the verified HTTPS origin with
   no path. Use a password manager to generate at least 32 random bytes
   encoded as URL-safe base64. Store the same dedicated value as the
   environment secret `FORECAST_WORKER_TOKEN` and the protected EC2
   `.env.prod` entry. Do not commit, print or reuse the token.
   Keep `timesfm-smoke` free of secrets. Leave the repository variable
   `TIMESFM_WEEKLY_ENABLED` unset until rollout is complete.

#### Single-port EC2 deployment

The optional `docker-compose.timesfm.yml` overlay uses HAProxy to serve
the legacy HTTP app and the HTTPS forecasting API on port 8000. The
internal worker paths reject plaintext. Public application traffic still
uses HTTP. Only health and the two worker endpoints are served over TLS.

- In the production env file set `API_BIND_ADDRESS=127.0.0.1`,
  `API_HOST_PORT=18000` and `FORWARDED_ALLOW_IPS` to the verified Docker
  bridge gateway for this host. Ports 18000, 18081 and 18443 must remain
  local. Keep the startup file and backup directory private.
- Place the server certificate and key in `~/.sectoral-timesfm/server.pem`
  on the host, readable only by proxy UID 99. Use a server certificate with
  an IP subject alternative name matching the endpoint. Keep the private
  issuer's public certificate in `~/.sectoral-timesfm/issuer.crt`.
- In the branch-restricted GitHub environment use the exact HTTPS origin
  including port 8000 and set `FORECAST_CA_B64` to single-line base64 of the
  public issuer PEM. Never upload a private key. The worker verifies the
  server name, dates and trust chain. Without this variable it uses normal
  public trust. A change in the EC2 public IP requires a new certificate.
- For future deployments include both files in the same Compose project
  with `docker compose --env-file .env.prod -f docker-compose.prod.yml -f docker-compose.timesfm.yml up -d --build --no-deps api forecast-proxy`.
  Check both health endpoints. Rotate the certificate before expiry
  (initial server certificate expires 25 December 2027). Recreate the
  proxy after replacing a bind-mounted certificate, update the public
  trust variable, and run a dry run. Keep this proxy running during a
  forecast-only rollback so existing HTTP clients retain their endpoint.

#### Run and verify

- Run **Weekly TimesFM tag forecasts** from the default branch in **smoke**
  mode first. It uses synthetic data without API calls. It downloads the
  pinned CPU runtime and the Google checkpoint, verifies finite predictions
  for 20 and 252 observations with 4 and 5 target sessions, and prints
  inference wall time and peak RSS in KiB. Check the total job duration
  and billed minutes separately.
- Test in staging first with its own endpoint, database and token. Use
  the environment settings above for staging before switching to production.
  Enable external mode on the API only once the checks pass and recreate
  the API container. **dry-run** is the manual default. It prepares and
  computes without submitting. **publish** sends a single validated batch.
  No manual date is accepted. Manual recovery covers only the latest
  completed final session and closes at 09:00 IST on the first target
  session, the [NSE pre-open](https://www.nseindia.com/market-data/market-timings).
- Verify `GET /api/intelligence/tag-forecasts` and the dashboard for the
  expected week, exchange session count, observations and estimates.
  Use `?label=defence` for a single tag's history. Repeating a completed
  run should report `already_complete`. Check row counts before and after.
  A lost response can be retried with the identical payload within the
  window. A conflicting or stale batch returns 409 and writes nothing.
- Repeat the dry run and one controlled publish in production. Then set the
  **repository** variable `TIMESFM_WEEKLY_ENABLED=true`. Monitor the first
  scheduled job. Cron is `15 14 * * 1-5` UTC (19:45 IST). Non-final days,
  insufficient history and completed weeks skip model installation.
  `data_not_ready` means no usable closing screener or NSE quote. Inspect
  ingestion if retries exhaust. `calendar_unavailable` requires calendar
  verification. The 35-minute timeout covers installation and inference.
- The [first synthetic CPU smoke test](https://github.com/Umang375/Sectoral-API-Stock-Screener/actions/runs/51818889541)
  on 25 December 2026 completed in 46 seconds including setup. The model step
  took 7.68 seconds and peaked at 2,171,724 KiB RSS. Both synthetic horizons
  passed. Measure a representative full batch separately.
- Record total duration, billed minutes, peak RSS, eligible, predicted,
  inserted, already saved and failures for the first smoke, skip and full
  publish runs. Full-batch runtime, peak memory, actual model accuracy, EC2 TLS,
  live migration state, account allowance and staging persistence are
  unverified until measured in their respective environments.
- **Rollback** — disable the workflow and schedule variable, turn off
  external mode, recreate the API container, then revoke the worker secret
  in both locations. Do not delete published rows. The dashboard continues
  showing saved history with forecasting off.

#### Worker contract and local verification

`POST /api/internal/tag-forecasts/prepare` takes a JSON object with an
optional `retry` boolean. `POST /api/internal/tag-forecasts/submit` accepts
the server's identity, input digest and one finite prediction per eligible
tag. Both require HTTPS and a dedicated bearer credential. The API
recomputes the batch and derives all persisted metadata. The cap is 2,000
tags and 256 KiB per submission. Batches exceeding it fail without partial
publication. Only the two HTTP steps receive the token. Inputs, predictions
and model files stay on the same temporary runner without artifacts or
workflow caches.

Run `python -m unittest discover -s tests` from `backend` with test settings.
Run `actionlint .github/workflows/timesfm-weekly.yml` from the repository
root. The offline tests use a fake model and SQLite. They do not establish
live PostgreSQL, runner or model performance.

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
