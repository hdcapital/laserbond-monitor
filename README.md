# lbl-tracker

External-data nowcast for **LaserBond (ASX:LBL)** — a surface-engineering
company with three segments:

* **Services** — mining maintenance/refurb, driven by physical mining
  activity and deferred-maintenance cycles
* **Products** — OEM wear components and steel-mill rolls, export-heavy,
  tungsten-carbide input costs
* **Technology** — lumpy licensing deals; event-driven, not macro-driven

Live source status, history depth and verified endpoints: **[SOURCES.md](SOURCES.md)**.

## Data integrity rules (non-negotiable)

1. **Nothing is ever fabricated, estimated, interpolated or backfilled.**
   If a source fails or lacks history the store keeps NULL and the gap is
   logged (`data/logs/gaps.jsonl`). Every row carries
   `series_id, date, value, source_url, retrieved_at`.
2. Ingesters were written against live responses; a source that stops
   matching reality turns CI red (**CI fails loudly on source drift**).
   A publisher that refuses automated access outright (every page 403s -
   `SourceBlockedError`) is an infrastructure block, not drift: it is
   marked BLOCKED in SOURCES.md and on the dashboard/email (derived from
   `data/logs/runs.jsonl`, clears on the next good run), CI reports it as
   a warning, and it is never evaded or stubbed.
3. No demo/seed/example numeric data anywhere in the repo. Dashboards
   render **NO DATA** for missing series, and a pulse whose latest month
   has under 50% of its input weight shows NO DATA - never the last
   scored value carried forward. (Unit tests use obviously
   synthetic in-memory fixtures that never touch the store.)
4. LBL's own reported figures live in `data/manual/lbl_filings.csv`, one row
   per figure with its filing URL; `lbl-tracker verify-filings` re-checks
   every one against the document text. Second halves are full year minus
   first half - arithmetic, flagged `derived`, never estimated.
5. Forecasts are always ranges, are labelled as forecasts, live in
   `docs/data/forecast.json` and are never written to the observation store.

## Layout

```
config.yaml                 weights / tickers / keywords - edit here
src/lbl_tracker/ingest/     one idempotent ingester per source
src/lbl_tracker/analytics/  pulses, LBL history, earnings forecast + walk-forward backtest
src/lbl_tracker/dashboard/  static HTML builder -> /docs (GitHub Pages)
data/parquet/observations/  the store (parquet, committed by CI)
data/parquet/events/        announcements, extractions, news flags
data/manual/                LBL's own filed figures, guidance, tech schedule - see its README
docs/                       dashboard (GitHub Pages)
tests/smoke/                live smoke tests, one per source
```

## Outputs

### Earnings forecast (`docs/forecast.html`)

P10 / median / P90 for revenue by segment, gross profit, EBITDA, PBT and
NPAT for the next two unreported halves, plus the **walk-forward track
record**: every half since 1H20 re-forecast using only information dated
before that half began, against two naive forecasts.

| Piece | Method | Out-of-sample record (to 2H26) |
|---|---|---|
| Services revenue | last half grown by one fitted slope on an equal-weight composite of four leading indicators (NSW coal export value, Newcastle coal price in A$, Weir orders growth, fitter job ads), each measured six months before the half ends | 8.8% average miss vs 10.4% for "same as last half" (12 halves) |
| Products revenue | the last reported half | 9.8% average miss (14 halves); no external indicator improved on it |
| Technology revenue | recurring run-rate + scheduled cell deliveries (`data/manual/lbl_tech_schedule.csv`) | lumpy by nature |
| Group revenue | sum of the above | 7.5% vs 7.4% naive - no edge |
| Profit before tax | revenue x margins - cost run-rate + Gateway share | A$0.64m average miss vs A$0.63m for "same half last year" - no edge |
| Guidance | when management guides a half (`data/manual/lbl_guidance.csv`) the simulation is conditioned on the range; the model-only figure is kept beside it | 2 guided metrics so far |

Read that table plainly: the only place external data has beaten a naive
forecast is Services revenue, by a modest margin on twelve halves. The
tool's value is a disciplined range and a live scorecard, not a proven edge.

### Indicator pulses (`docs/index.html`)

| Output | Composition |
|---|---|
| **Services Pulse** | NSW coal export value, RBA commodity index, ABS mining capex (actual + expectations), QLD coal tonnes, Pilbara iron ore, metres drilled |
| **Products Pulse (context only)** | Weir orders growth, US steel, rig counts, AUD - **no tested link to Products revenue** (rank correlation negative on 22 halves) |
| **Margin Pulse** | tungsten carbide import price (US Census) + fitter/welder vacancy tightness + AUD — all inverted (higher pulse = margin tailwind) |
| **Technology Pipeline** | deals at their furthest stage (lead → trial → agreement → cell ordered → commissioned → recurring), contracted value where stated — **facts, never scored** |

Pulses are −100…+100 composites of 5-year rolling z-scores (window,
minimum history and clipping in `config.yaml → zscore`). A component
enters a month only if its latest observation is within its
`max_stale_months` (frequency alignment; the store itself is never
forward-filled). Weights renormalise over available components; below 50%
available weight the pulse reports NO DATA.

## Running

```bash
pip install -e ".[dev]"
cp .env.example .env       # fill in secrets

lbl-tracker probe          # live endpoint diagnostics (no writes)
lbl-tracker ingest         # all sources, idempotent
lbl-tracker pulses         # composites -> data/parquet/pulses.parquet + docs/data
lbl-tracker dashboard      # static dashboard -> docs/index.html
lbl-tracker history        # rebuild the half-year history from data/manual/lbl_filings.csv
lbl-tracker verify-filings # re-check every filed figure against its source document
lbl-tracker forecast       # earnings ranges + walk-forward record -> docs/forecast.html
lbl-tracker backtest       # pulse-vs-segment rank correlations (22 halves)
lbl-tracker status         # per-series freshness
lbl-tracker duckdb         # rebuild DuckDB views over the parquet store
lbl-tracker email          # monthly brief (SMTP secrets)

pytest tests/unit          # fast, no network
pytest -m live tests/smoke # live source-drift gate
```

## Automation (GitHub Actions)

| Workflow | Schedule | Does |
|---|---|---|
| `verify` | on push + manual | unit tests, live probes, live smoke tests |
| `ingest-weekly` | Mon 20:30 UTC | full ingest → pulses → dashboard → commit → `check-results` gate; live smoke tests (run even if ingest failed) |
| `announcements-daily` | every 6h | ASX announcements + tungsten flags → dashboard → commit → `check-results` gate |
| `email-monthly` | 1st, 21:00 UTC | monthly SMTP brief |

Cron triggers run on the **default branch**; enable GitHub Pages
(Settings → Pages → deploy from branch, `/docs`) to publish the dashboard.

### Secrets (Actions repository secrets; also `.env` locally)

| Secret | Needed for |
|---|---|
| `FRED_API_KEY` | FRED series - US steel new orders, coal, diesel, Brent, copper, iron ore (public CSV fallback works without it) |
| `OPENAI_API_KEY` | announcement PDF classification (Emeco/Mitchell/Mader/LBL Technology events) and LBL guidance/trading extraction (`lbl_disclosures`, every figure checked against the PDF text); model set by repo variable `OPENAI_MODEL` (default `gpt-5-mini` in config.yaml) |
| `SMTP_HOST/PORT/USER/PASSWORD/FROM/TO` | monthly email brief. Gmail: host `smtp.gmail.com`, port `587`, user/from = the Gmail address, password = a 16-char [App Password](https://myaccount.google.com/apppasswords) (needs 2-Step Verification; regular passwords won't work) |
| `SEC_CONTACT_EMAIL` | polite EDGAR User-Agent (optional) |
| `CENSUS_API_KEY` | free US Census trade API key - tungsten carbide / powder import prices and pump-part imports from Australia (dormant without it) |
| `IMPORTGENIUS_API_KEY` | optional bill-of-lading module (dormant without it) |

## Backtest

Two separate checks, both reproducible from the repo:

* `lbl-tracker forecast` - the walk-forward test described above. Indicator
  z-scores, the model slope, margins and cost run-rates are re-estimated at
  every step from earlier halves only.
* `lbl-tracker backtest` - rank correlations of each pulse (0-12 month
  leads) with same-half segment growth on the 22 halves 1H16-2H26. Services
  Pulse vs Services growth is about +0.45; Products Pulse vs Products
  growth is negative at every lead.

Earlier comments in this repo quoted correlations of +0.7 to +0.87 from ten
halves. They did not reproduce on the full history and have been removed.
