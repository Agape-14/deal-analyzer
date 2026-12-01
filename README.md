# Kenyon Deal Analyzer

Upload real-estate deal documents, review cited figures with Codex, and
approve the values that feed deal scoring and comparisons. Track investments,
distributions, and portfolio performance. See nearby amenities and rental
context on the location map.

```
┌────────── Next.js 15 (App Router) ──────────┐    ┌───── FastAPI ─────┐
│                                             │    │                   │
│  /             Dashboard + pipeline widgets │    │  /api/deals/*     │
│  /deals/[id]   Overview / Metrics /         │ ◀──▶  /api/investments │
│                Cashflow / Location /        │    │  /api/developers  │
│                Documents / Analyst          │    │  /api/auth/*      │
│  /portfolio    J-curve + positions          │    │  /api/chat        │
│  /compare      8 presets + custom           │    │  /api/reports/*   │
│  /developers   Sponsor book + detail        │    │  /api/notifications│
│                                             │    │                   │
│  ⌘K palette · ? shortcuts · Bell · Themes   │    │  SQLite + Alembic │
└─────────────────────────────────────────────┘    └───────────────────┘
             cookie auth (HttpOnly, Secure, SameSite=lax)
```

## Quickstart

```bash
# 1. Backend
python -m pip install -r requirements.txt
alembic upgrade head
python -m uvicorn app.main:app --port 8000

# 2. Frontend (separate terminal)
cd web
npm install
npm run dev          # → http://localhost:3000

# 3. Open the app
open http://localhost:3000
```

On first boot the app is **open** (no auth). To enable:

```bash
python -m app.auth hash YOUR_PASSWORD
# copy the $2b$... hash, then:
export AUTH_USERNAME=admin
export AUTH_PASSWORD_HASH='$2b$12$...'
export AUTH_SECRET="$(python -c 'import secrets; print(secrets.token_urlsafe(48))')"
python -m uvicorn app.main:app
```

For Railway deployment, see [`DEPLOY.md`](DEPLOY.md).

## Tech stack

**Backend** — FastAPI 0.x · SQLAlchemy async (aiosqlite) · Alembic ·
PyMuPDF + Tesseract for PDF / OCR · httpx · bcrypt
(auth) · Starlette SessionMiddleware (cookie signing).

**Frontend** — Next.js 15 App Router · React 19 · TypeScript (strict) ·
Tailwind · Framer Motion · Recharts · MapLibre GL · Radix UI
primitives · Sonner (toasts) · cmdk (command palette).

**Services** — Codex review handoff · optional OpenAI API credit review ·
OpenStreetMap Nominatim and Overpass · HUD Fair Market Rents ·
optional Brave Search.

## Architecture

See [`ARCHITECTURE.md`](ARCHITECTURE.md) for a deeper read. Highlights:

- **Data-integrity layer** — every extracted metric carries
  provenance (which doc, which page, when, verified-by-whom). Re-
  extraction can't overwrite a real value with null. Cross-document
  conflicts are flagged, not silently resolved. `smart_merge` in
  `app/services/data_integrity.py` is the single entry point.

- **Review pipeline** — read uploaded PDFs and workbooks locally. Send a
  source packet to Codex and import the cited draft, or request an OpenAI
  draft if the API credit option is enabled. Preview selected values
  before approval and validate their citations, funding, and return context.

- **Rate limiting** — in-memory token buckets on AI / upload / auth
  paths. Keyed by session user when available, else client IP.

- **Location intelligence** — Nominatim geocodes the address, Overpass
  returns 8 POI categories in a radius, HUD gives zip-level rent
  context. All free, all optional, 7-day cache on the deal row.

## Environment

| Variable | Used for | Default |
|---|---|---|
| `DEAL_REVIEW_PROVIDER` | Enable optional credits with `openai` | `codex` |
| `OPENAI_API_KEY` | Project key required for optional API review | — |
| `DEAL_REVIEW_MAX_USD` | Spending limit per API review | `10` |
| `DEAL_REVIEW_AUTO_AFTER_UPLOAD` | Automatically queue configured OpenAI review | `0` |
| `AUTH_USERNAME` | login username | `admin` |
| `AUTH_PASSWORD_HASH` | bcrypt hash from `python -m app.auth hash ...` | — (auth off) |
| `AUTH_SECRET` | session cookie signing key (32+ chars) | ephemeral |
| `SESSION_HTTPS_ONLY` | cookie Secure flag | auto (`1` on Railway) |
| `DB_DIR` | where SQLite lives | repo root |
| `DATABASE_URL` | override to use Postgres etc. | — |
| `HUD_API_TOKEN` | enables rent context on the map | — (optional) |
| `BRAVE_API_KEY` | enables live search in `/market-research` | — (optional) |
| `LOG_LEVEL` | Python logging level | `INFO` |

## Development

```bash
# Run the full test suite (pytest + FastAPI test client)
python -m pytest                    # 56 tests in ~15s

# Add a migration
# 1) change app/models.py
alembic revision --autogenerate -m "what changed"
alembic upgrade head

# Frontend typecheck + build
cd web
npx tsc --noEmit
npx next build
```

Seed scripts: `scripts/seed-portfolio.sh` drops realistic test data
(3 sponsors, 5 investments, 37 distributions) into a running dev API.

## Repository layout

```
app/                  FastAPI app
  auth.py             bcrypt + session helpers + CLI (hash)
  config.py           model IDs, env probe
  rate_limit.py       token-bucket limiter
  security_headers.py HSTS / XFO / CSP middleware
  main.py             app + middleware stack + healthz
  database.py         SQLAlchemy async engine + init_db
  models.py           6 tables: developers / deals / deal_documents /
                      deal_chats / investments / distributions / notifications
  routers/            one file per resource (deals.py is the big one)
  services/           pure-ish business logic
    data_integrity.py smart_merge / conflicts / provenance / locks
    deal_extractor.py review field definitions and normalization
    source_evidence.py citation matching and source validation
    openai_review.py optional API review draft
    deal_scorer.py    7 weighted categories
    deal_validator.py Burke rules (asset-class aware)
    math_checker.py   deterministic arithmetic sanity
    cashflow_projector.py  per-deal cashflow timeseries
    waterfall_calculator.py LP/GP waterfall
    portfolio_analytics.py portfolio IRR + breakdowns
    pipeline_analytics.py  dashboard widget data
    pdf_extractor.py  PyMuPDF + OCR
    location_intelligence.py Nominatim + Overpass + HUD
    market_data.py    structured market data
    notifications.py  emit / mark-read helpers

alembic/              migrations (env.py uses our Base + DATABASE_URL)
tests/                56 tests — services + API smoke

web/src/              Next.js app
  app/                App Router routes (+ loading / error / not-found)
  components/         Feature modules, one per domain concern
  lib/                types + api client + formatters
  middleware.ts       session-cookie redirect to /login
```

## Status

The site is deployed at [Deal Analyzer](https://deals.conpulseai.com). See
[production release and validation](docs/RELEASE_VALIDATION.md) for the exact
commit gate, saved-deal checks and recovery procedure. GitHub Actions runs the
backend and frontend suites with disposable synthetic deal records.
