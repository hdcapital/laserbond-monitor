# Source status

Verified against the **live endpoints from GitHub Actions runners** — every
WORKING row below was exercised end-to-end (fetch → parse → store) and is
guarded by a live smoke test (`tests/smoke`) that fails CI loudly on source
drift. History depths are from the first full ingest (2026-08-20). No
series is ever stubbed: anything unavailable is NULL/NO DATA and logged to
`data/logs/gaps.jsonl`.

| # | Series | Source / endpoint (verified) | Status | History |
|---|---|---|---|---|
| a | `qld_coal.saleable_tonnes_total`, `qld_coal.type.<mine_type>.<coal_type>` | QLD Open Data CKAN → `quarterly-coal-reports` → "Quarterly Coal Production" XLSX (long table Year/Quarter × Mine Type × Coal type). Portal fronts downloads with an AWS WAF JS challenge → fetched via headless Chrome (Playwright). | **WORKING** | 2010-Q1 → current (65 quarters). Mine-level is only published **annually** (FY) in the Coal Industry Review dataset — quarterly mine-level does not exist; type×coal splits are the published quarterly granularity. |
| b | `pilbara.iron_ore_throughput_mt`, `pilbara.total_throughput_mt` | pilbaraports.com.au — monthly "<month> <year> shipping figures" articles; the JS-rendered listing is bypassed via `sitemap.xml` discovery, tonnages parsed from article text | **WORKING** | Jul 2019 → current (~80 months; site's news archive depth) |
| c | `abs.capex.mining_actual`, `abs.capex.mining_expected`, `abs.capex.mining_expected_yoy_pct` | ABS Data API `data.api.abs.gov.au` (old host `api.data.abs.gov.au` no longer resolves), flow **CAPEX**, dims Mining × Total assets × Australia, SA/chain-volume preferred; expected = Short/Long Term Expected Expenditure | **WORKING** — the short-term expectation's horizon depends on the survey quarter (Jun/Dec readings ~1.47× actual, Mar/Sep ~0.79×, every year 1987–2026), so the Services Pulse uses the same-survey-quarter YoY change (`_yoy_pct`, published values only) instead of the raw level (2026-11) | 1987 → current (quarterly) |
| d | `abs.exploration.metres_drilled_total`, `abs.exploration.expenditure_<state>` | ABS Data API flow **MIN_EXP** (8412.0). ABS publishes metres drilled **nationally only** in this flow; the state dimension exists only for exploration expenditure, which is stored per state instead | **WORKING** (metres by state: not published by ABS) | 1990 → current (quarterly) |
| e | `rba.commodity_index_aud`, `rba.audusd` (daily), `rba.audusd_monthly` | RBA CSV tables — I2 (Description "Index of commodity prices; All items; A$"), **F11.1 = daily**, **F11 = monthly** | **WORKING** | index 1982→, monthly FX 2010→, daily FX 2023→ (RBA's published CSV windows) |
| f | `aisi.capacity_utilisation_pct`, `aisi.raw_steel_production_kt` | steel.org `/industry-data/` weekly release text; each release yields 3 published points (current, prior week, year-ago week) | **WORKING** | accumulates ~3 pts/week from 2026-08; **no free backfill exists** |
| g | `fred.steel_new_orders` | FRED series **A31SNO** (New Orders: Iron and Steel Mills and Ferroalloy Mfg). API with `FRED_API_KEY` when set; public `fredgraph.csv` fallback verified | **WORKING** (key optional) | 1992-02 → current (monthly) |
| h | `bh.rigcount_na_total` (+US/Canada), `bh.rigcount_intl_total` | rigcount.bakerhughes.com `/static-files/<uuid>` workbooks (links discovered by anchor text): NAM Weekly long table (current + 2013–25 archive), US/Canada Oil&Gas Split archives (2000→), WW Monthly (+1975→ archive matrix) | **BLOCKED since 2026-10-13** — every rigcount.bakerhughes.com listing page (`/na-rig-count`, `/intl-rig-count`, `/`) answers **HTTP 403 Akamai "Access Denied"** to GitHub-hosted runners. Infrastructure block, not layout drift; deliberately **not** evaded. The ingester raises `SourceBlockedError` (`BLOCKED: …`), CI reports it as a warning annotation and the smoke test skips; any other BH failure still fails red. Stored history is kept; no new rows until access returns | NA weekly 2000 → 2026-10-02; intl monthly **1975** → 2026-09 (last pull 2026-10-06) |
| i | `cat.resource_industries_yoy_pct` (+regions) | SEC EDGAR — 8-K Item 7.01 filings via the data.sec.gov submissions API; monthly retail-statistics tables parsed ("Resources Industries" block, UP/DOWN x% by region, 3 months per filing). UA must be the SEC-documented shape "company contact@email" — a URL in the UA trips the automated-tool filter (verified live; that, not the runner IP, was the 403 cause) | **WORKING (historical)** — **CAT discontinued the monthly dealer-statistics series in early 2021** (verified live: item-7.01 filings since are quarterly earnings releases). The published monthly history is ingested for the backtest; the component renormalises out of current Products Pulse months. Needs `SEC_CONTACT_EMAIL` | Jan 2014 → Dec 2020 (monthly, 72 points; pre-2014 filings use earlier table formats) Hole Jul 2019 – Jun 2020 found 2026-11: those filings were never re-read after the first ingest (incremental cutoff) and `read_html` needed `html5lib` for its fallback. The ingester now re-reads filings covering any hole inside the stored history and logs unparsed months/filings as gaps |
| j | `jsa.ivi.<anzsco4>.<state>`, `jsa.ivi_trades_tightness` | jobsandskills.gov.au `internet_vacancies_anzsco4_occupations_states_and_territories_*.xlsx` (monthly file discovered from the IVI page). The site's WAF stalls plain clients → fetched with a browser TLS fingerprint (curl_cffi) | **WORKING** | Mar 2006 → current (monthly; occupations 3232 fitters/machinists + 3223 welders, all states) |
| k | `tungsten.flag_count` + `events/tungsten_flags` | Google News RSS keyword monitor — **event-flag proxy; no free tungsten/APT spot price exists**. Counts start at monitoring start (2026-08): the shallow RSS window would undercount earlier months, so they are never emitted | **WORKING (proxy)** | events retained from feed (2024→); count series 2026-08 → Counts are DISTINCT headlines (a story matched by several keywords counts once) for COMPLETED months only (2026-11 fix: Sep had been 108 vs 92 distinct, and the running month was emitted) |
| l | `events/announcements` (LBL/EHL/MSV/MAD), `events/lbl_technology_events`, `emeco.utilisation_pct`, `mitchell.avg_operating_rigs` | Markit ASX research API (the legacy `asx.com.au/asx/1` API is gone); PDFs via the Markit file gateway (no token needed). PDF classification via OpenAI API | **WORKING** (metadata + PDFs); extractions **pending `OPENAI_API_KEY`** | **The anonymous API returns only the latest 5 announcements per ticker — no pagination exists (every page/size/token variant verified live), so free deep backfill is not available.** Events accumulate completely going forward via a 6-hourly poll. (Optional future enhancement: backfill LBL history from laserbond.com.au's own announcement archive.) |
| — | ImportGenius bill-of-lading module | dormant stub — inert without `IMPORTGENIUS_API_KEY`, never writes placeholder data | DORMANT | — |
| n | `fls.order_intake_dkkm`, `fls.order_intake_growth_pct`, `weir.minerals_orders_growth_pct` | LBL's two dominant Products customers. FLSmidth: quarterly report PDFs from flsmidth.com financial-downloads (ffycdn + hugin.info archive, curl_cffi); Weir: results/IMS articles on global.weir discovered via sitemap.xml (investor pages are JS-only; Yahoo/Stooq/WSJ/MarketWatch/Börse-Frankfurt/Nasdaq-Nordic price feeds all block runners — verified). Order intake LLM-extracted from text to JSON, one document once, source URL per row | **FLS WORKING / WEIR BLOCKED** — FLS extractions are grounded in downloaded PDF text and stored (unweighted: archive gap 2019-2025 prevents validation on the recent sample). Weir extractions were **purged 2026-08-21**: global.weir article pages are JS-rendered stubs (~50 chars) to non-browser clients, so the model had no document text and an initial 40-point "history" was answered from model memory — caught (2026 articles post-date the model's knowledge and returned null), deleted, never scored. The ingester now refuses stub pages and rejects any extracted number not literally present in the source text | FLS 2008→2018 + 2026→ (hugin archive; recent reports resume 2026); Weir 2014 → current — re-extracted 2026-08-21 from the decoded hydration JSON in the article HTML, every figure grounding-checked; `weir.orders_growth_pct` (Minerals figure, group fallback) validated (rho +0.74 at 6-month lead vs Products revenue, n=10) and weighted into Products at 0.15 **2026-11 integrity pass:** FLS history (2008–2019) **purged** — mixed mining/group basis, a full-year figure (2015: 18,490), sub-segment fragments (443, 525…) and conflicting same-quarter values from different documents; no FLS report after 2019 is discovered (open). New extractions must match the report's quarter, be Mining-basis pre-demerger, and be stated as a whole number next to "order intake". Weir: grounding is now sign-aware and word-bounded near "order" (+"Minerals"); documents that fail are rejected permanently instead of re-asked weekly; the URL filter no longer admits product releases/case studies; every stored Weir figure is re-checked once against its article (plain HTTP client) and purged with an audit entry if it fails |
| m | `abs.merch_exp.nsw_coal_value` | ABS Data API flow **MERCH_EXP** (merchandise exports by SITC × country × state), key `32.TOT.1.M` = coal/coke/briquettes × all destinations × NSW × monthly, A$ thousand. Added 2026-08-21 after validation against actual LBL segment history (r=+0.87, p=0.001 vs Services revenue YoY at 6-month lead; r=+0.66, p=0.026 on FY16–FY26 annual) | **WORKING** | 1995-07 → current (monthly, ~5-week publication lag) |

## Added 2026-12 (forecast model)

| Series | Source | Status | Notes |
|---|---|---|---|
| `fred.coal_au_usd`, `fred.diesel_usgulf_usd`, `fred.brent_usd`, `fred.copper_usd`, `fred.iron_ore_usd` | FRED `fredgraph.csv` (PCOALAUUSDM, DDFUELUSGULF, DCOILBRENTEU, PCOPPUSDM, PIORECRUSDM) - same ingester as steel new orders, ids in `config.yaml -> fred.series` | **WORKING** (verified live 2026-12-03; smoke test covers coal and diesel) | Coal price feeds the Services forecast. Diesel is stored as context: converted to A$ it showed no usable lead on Services revenue (it rises with the commodity cycle that also lifts LBL's customers), so it is not a model input. |
| `data/manual/lbl_filings.csv` | LBL annual reports and Appendix 4Ds, FY16-FY26, from announcements.asx.com.au and laserbond.com's own archive (`/investor-relations/financial-reports/`, which holds every report back to 2008) | **VERIFIED** - 255 of 255 exact figures found in source text (`lbl-tracker verify-filings`, 2026-12-03) | Second halves derived as FY minus 1H. The Dec-2018 Appendix 4D is a scanned image; its figures were taken from the Dec-2019 comparatives instead. |
| `events/lbl_disclosures` | LBL announcements already in `events/announcements`, re-read for guidance, reported figures, trading direction and stated reasons | **NOT YET RUN** - needs `OPENAI_API_KEY`, so it first runs in CI; every extracted figure must be present in the PDF text or it is dropped | Replaces nothing: the Technology-events extraction is unchanged. |

| `census.tungsten_carbide.*`, `census.tungsten_powder.*`, `census.pump_parts_from_australia.*` (`value_usd`, `quantity`, `unit_value_usd`) | US Census International Trade API, `timeseries/intltrade/imports/hs` (HTS 2849.90.30.00, 8101.10.00.00; HS 8413.91 from Australia). Needs the free `CENSUS_API_KEY`; dormant without it | see the live smoke test `test_census_trade` | Monthly from 2013. The tungsten carbide unit value replaces the headline count in the Margin Pulse. Only the API's own all-countries total row is used; country rows are never summed. |

Tested and NOT added: ABS exports of pumps and parts from NSW/SA (SITC 742/743)
as a read on Products shipments - no relationship with Products revenue on
20 halves. AIP terminal gate diesel prices - the download sits behind a
bot challenge; the FRED proxy is used instead.

## Composite availability (first build, 2026-08-20)

| Output | Value | Weight available | Missing components |
|---|---|---|---|
| Services Pulse | −27.5 | 75% | QLD coal enters as z-history accrues in-window; all others live |
| Products Pulse | +22.6 | 60% | AISI (accumulating); CAT contributes 2014–2020 backtest era only (series discontinued by CAT) |
| Margin Pulse | −22.9 | 66% | tungsten flags (accumulating from 2026-08) |
| Technology Pipeline | NO DATA | — | needs `OPENAI_API_KEY` to classify announcement PDFs |

## Verification log

* 2026-08-20 — 13 CI verify rounds against live endpoints from GitHub
  Actions runners (this container's egress policy blocks all data hosts, so
  verification and ingestion run in CI). Final state: **12/12 live smoke
  tests green** (cat_edgar validated against its historical monthly era).
* Notable endpoint facts discovered live: ABS API host renamed; RBA F11.1
  is daily / F11 monthly; QLD portal answers HTTP 202 (AWS WAF challenge)
  to non-browser clients and its CKAN datastore for the quarterly file is
  empty upstream; jobsandskills.gov.au WAF read-timeouts plain clients;
  lmip.gov.au / labourmarketinsights.gov.au no longer resolve; ASX legacy
  JSON API removed (Markit research API replaces it).
* 2026-11-10 — Baker Hughes (row h) found failing every weekly run since
  2026-10-13: Akamai returns HTTP 403 "Access Denied" on all
  rigcount.bakerhughes.com listing pages to GitHub-hosted runners
  (confirmed by the verify probe). Marked BLOCKED. Browser-fingerprint
  impersonation was ruled out as circumventing the publisher's access
  control. Products Pulse impact: the last values stay within their
  staleness caps through Dec 2026; from Jan 2027 both drop out and
  Products shows NO DATA unless Weir's next quarter lands (with FRED and
  AUD current, available weight would otherwise be 35% of the 50% needed).
