"""What LaserBond itself says about trading: guidance, order book, segment
figures and the reasons given - extracted from its own announcements.

Before 2026-12 the LBL prompt asked only about Technology licensing, so a
trading update that guided 1H FY27 revenue to $19-20m was stored as one
Komatsu event and nothing else. This pass reads the announcements already
in events/announcements (results, trading updates, AGM addresses,
presentations) and stores one row per document in events/lbl_disclosures.

Integrity: every dollar figure the model returns must be literally present
in the PDF's own text (digits compared, $m / million forms accepted) or it
is dropped and logged - the model is never trusted for a number.
Needs OPENAI_API_KEY; without it nothing is written.
"""
from __future__ import annotations

import io
import json
import logging
import re
import time

import pandas as pd

from .. import llm_client
from ..http import get, make_session
from ..store import log_gap, now_utc, read_events, write_events

log = logging.getLogger("lbl_tracker.lbl_disclosures")

SOURCE = "lbl_disclosures"
RELEVANT = ("result", "trading update", "agm", "address", "presentation",
            "annual report", "appendix 4", "half year", "guidance", "outlook",
            "licens", "agreement", "contract", "investor")

PROMPT = """This is an ASX announcement PDF from LaserBond (LBL), a surface-engineering
company with three segments: Services, Products and Technology (plus a 40%
stake in Gateway). Extract ONLY what the document states. Reply with one JSON object:
{"guidance": [                      // forward-looking numbers or statements
   {"fiscal_half_or_year": "<e.g. 1H FY27, 2H FY27, FY27>",
    "metric": "<revenue|ebitda|pbt|npat|other>",
    "low_aud": <number or null>, "high_aud": <number or null>,
    "statement": "<short faithful quote or paraphrase>"}],
 "reported": [                      // figures reported for a period just ended
   {"period": "<e.g. 1H FY26, FY26, Q1 FY27>", "segment": "<group|services|products|technology|gateway>",
    "metric": "<revenue|gross_margin_pct|ebitda|pbt|npat|cash|order_book_change_pct>",
    "value": <number>}],
 "trading_direction": "<stronger|in_line|weaker|not_stated> versus prior expectations",
 "reasons": ["<each stated cause of strength or weakness, one short phrase>"],
 "customers_named": ["<any customer / OEM named>"],
 "summary": "<one sentence>"}
Dollar values in AUD as full numbers (19.0 million -> 19000000). Use empty lists
when nothing is stated. Never estimate or infer a number."""


def is_relevant(headline: str) -> bool:
    low = str(headline).lower()
    return any(k in low for k in RELEVANT)


def number_in_text(value, text: str) -> bool:
    """True when `value` appears in the document as digits: 19000000 matches
    "19,000,000", "$19.0m", "19.0 million", "19m"; 58.3 matches "58.3%"."""
    if value is None:
        return True
    try:
        v = float(value)
    except (TypeError, ValueError):
        return False
    flat = re.sub(r"\s+", "", text.lower())
    forms = set()
    a = abs(v)
    if a >= 1000:
        forms.add(f"{int(round(a)):,}")
        forms.add(str(int(round(a))))
    if a >= 1e5:
        m = a / 1e6
        for nd in (0, 1, 2, 3):
            txt = f"{m:.{nd}f}"
            if abs(float(txt) - m) < 5e-7 * max(1, 10 ** (3 - nd)) or nd == 3:
                for suffix in ("m", "million"):
                    forms.add(f"{txt}{suffix}")
    if a < 1000:
        for nd in (0, 1, 2):
            txt = f"{a:.{nd}f}"
            if abs(float(txt) - a) < 1e-9:
                forms.add(txt)
    for form in forms:
        # digit boundary: "9.0m" must not match inside "19.0m"
        if re.search(rf"(?<![\d.]){re.escape(form)}(?!\d)", flat):
            return True
    return False


def ground(result: dict, text: str) -> tuple[dict, list[str]]:
    """Null every extracted number that is not in the document text."""
    dropped = []
    for g in result.get("guidance") or []:
        for key in ("low_aud", "high_aud"):
            if g.get(key) is not None and not number_in_text(g[key], text):
                dropped.append(f"guidance {g.get('fiscal_half_or_year')} {key}={g[key]}")
                g[key] = None
    kept = []
    for r in result.get("reported") or []:
        if r.get("value") is not None and not number_in_text(r["value"], text):
            dropped.append(f"reported {r.get('period')} {r.get('segment')} "
                           f"{r.get('metric')}={r['value']}")
            continue
        kept.append(r)
    result["reported"] = kept
    return result, dropped


def pdf_text(pdf_bytes: bytes) -> str:
    from pypdf import PdfReader
    return " ".join((p.extract_text() or "")
                    for p in PdfReader(io.BytesIO(pdf_bytes)).pages)


def ingest(limit: int = 15) -> dict:
    announcements = read_events("announcements")
    if announcements.empty:
        return {"rows_written": 0}
    lbl = announcements[announcements["ticker"] == "LBL"]
    lbl = lbl[[is_relevant(h) for h in lbl["headline"]]]
    done = read_events(SOURCE)
    done_ids = set(done["id"]) if len(done) else set()
    pending = lbl[~lbl["id"].isin(done_ids)].sort_values("date", ascending=False).head(limit)
    if pending.empty:
        return {"rows_written": 0, "pending": 0}
    if not llm_client.have_key():
        log_gap(SOURCE, "extractions", f"{len(pending)} LBL announcements pending: "
                                       "OPENAI_API_KEY not set")
        return {"rows_written": 0, "pending": int(len(pending))}
    session = make_session()
    rows, retrieved = [], now_utc()
    for _, item in pending.iterrows():
        try:
            pdf = get(item["url"], session=session).content
            text = pdf_text(pdf)
            if len(text.strip()) < 200:
                log_gap(SOURCE, item["id"], "PDF has no extractable text (scanned?) - "
                                            "skipped, figures could not be grounded")
                continue
            result = llm_client.extract_json_from_pdf(pdf, PROMPT)
            result, dropped = ground(result, text)
            if dropped:
                log_gap(SOURCE, item["id"], "ungrounded figures dropped: "
                        + "; ".join(dropped)[:800])
        except Exception as exc:  # noqa: BLE001
            log_gap(SOURCE, item["id"], f"extraction failed: {exc}")
            continue
        rows.append({
            "id": item["id"], "date": str(item["date"])[:10],
            "headline": item["headline"],
            "market_sensitive": bool(item.get("market_sensitive", False)),
            "trading_direction": result.get("trading_direction"),
            "summary": result.get("summary"),
            "reasons": json.dumps(result.get("reasons") or []),
            "customers_named": json.dumps(result.get("customers_named") or []),
            "guidance": json.dumps(result.get("guidance") or []),
            "reported": json.dumps(result.get("reported") or []),
            "source_pdf_url": item["url"], "model": llm_client.model_name(),
            "retrieved_at": retrieved,
        })
        time.sleep(0.5)
    if not rows:
        return {"rows_written": 0, "pending": int(len(pending))}
    stats = write_events(SOURCE, pd.DataFrame(rows), key="id")
    return {"rows_written": stats["rows_written"], "rows_total": stats["rows_total"]}
