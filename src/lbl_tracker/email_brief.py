"""Monthly email brief via SMTP.

Requires SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASSWORD, SMTP_FROM,
SMTP_TO. Fails loudly when secrets are missing so a silently-dead brief
can't go unnoticed. The HTML uses inline styles only (email clients strip
stylesheets); colors mirror the dashboard palette.
"""
from __future__ import annotations

import html
import json
import logging
import os
import smtplib
from datetime import datetime, timezone
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

from .config import REPO_ROOT, cfg

log = logging.getLogger("lbl_tracker.email")

REQUIRED = ["SMTP_HOST", "SMTP_PORT", "SMTP_USER", "SMTP_PASSWORD", "SMTP_FROM", "SMTP_TO"]

INK = "#0b0b0b"
INK2 = "#52514e"
MUTED = "#898781"
BLUE = "#2a78d6"
RED = "#e34948"
SERIOUS = "#b95328"
HAIRLINE = "#e1e0d9"
SURFACE = "#fcfcfb"


def _require_env() -> dict:
    missing = [k for k in REQUIRED if not os.environ.get(k, "").strip()]
    if missing:
        raise RuntimeError(f"email brief: missing SMTP secrets: {missing}")
    return {k: os.environ[k].strip() for k in REQUIRED}


def _esc(value) -> str:
    return html.escape(str(value if value is not None else "—"))


def _num(value):
    """None for missing/NaN, float otherwise (parquet round-trips NaN)."""
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return None if value != value else value


def _aud(value) -> str:
    value = _num(value)
    if value is None:
        return "—"
    if abs(value) >= 1e6:
        return f"A${value / 1e6:,.1f}m"
    if abs(value) >= 1e3:
        return f"A${value / 1e3:,.0f}k"
    return f"A${value:,.0f}"


def _chip(value) -> str:
    """Sign-colored value chip; NO DATA in muted gray."""
    if value is None:
        return (f'<span style="display:inline-block;padding:2px 10px;border-radius:10px;'
                f'background:#f0efec;color:{MUTED};font-weight:600;font-size:13px;">'
                f'NO DATA</span>')
    color = BLUE if value >= 0 else RED
    sign = "+" if value > 0 else ""
    return (f'<span style="display:inline-block;padding:2px 10px;border-radius:10px;'
            f'background:{color};color:#ffffff;font-weight:700;font-size:14px;">'
            f'{sign}{value:.1f}</span>')


def _delta(history: list) -> str:
    """Month-on-month change from the pulse history, if both months exist."""
    vals = [h["value"] for h in history if h.get("value") is not None]
    if len(vals) < 2:
        return ""
    change = vals[-1] - vals[-2]
    arrow = "▲" if change > 0 else ("▼" if change < 0 else "◆")
    color = BLUE if change > 0 else (RED if change < 0 else MUTED)
    return (f'<span style="color:{color};font-size:12px;font-weight:600;">'
            f'{arrow} {change:+.1f} m/m</span>')


def _section(title: str, body: str, subtitle: str = "") -> str:
    sub = (f'<span style="color:{MUTED};font-weight:400;font-size:12px;"> — {subtitle}'
           f'</span>' if subtitle else "")
    return (f'<tr><td style="padding:22px 28px 0 28px;">'
            f'<div style="font-size:15px;font-weight:700;color:{INK};'
            f'padding-bottom:8px;border-bottom:1px solid {HAIRLINE};">{title}{sub}</div>'
            f'</td></tr><tr><td style="padding:10px 28px 4px 28px;">{body}</td></tr>')


# ---------------------------------------------------------------------------
# The brief is written for someone with two minutes: the answer first, then
# what changed, then the evidence. Method notes live on the dashboard.
# ---------------------------------------------------------------------------
ADMIN_HEADLINES = ("director's interest", "directors interest", "director’s interest",
                   "dividend", "quotation of securities", "results of meeting",
                   "general meeting result", "notice of annual", "proxy",
                   "corporate governance", "appendix 3", "appendix 2a", "cosec",
                   "company secretary", "buy-back")
GOOD, BAD, NEUTRAL = "#1f7a3d", RED, MUTED


def _m(v, nd=1) -> str:
    v = _num(v)
    return "—" if v is None else f"{v / 1e6:.{nd}f}"


def _pct_change(new, old) -> float | None:
    new, old = _num(new), _num(old)
    if new is None or old is None or old == 0:
        return None
    return (new / old - 1.0) * 100.0


def _result_month(fiscal_half: str) -> str:
    """LBL reports first halves in late February, full years in late August."""
    yy = 2000 + int(fiscal_half[2:])
    return f"late Feb {yy}" if fiscal_half.startswith("1H") else f"late Aug {yy}"


def _fy(fiscal_half: str) -> str:
    return f"{fiscal_half[:2]} FY{fiscal_half[2:]}"


def _half_words(fiscal_half: str) -> str:
    yy = 2000 + int(fiscal_half[2:])
    return (f"six months to Dec {yy - 1}" if fiscal_half.startswith("1H")
            else f"six months to Jun {yy}")


def _series_change(obs, series_id: str, months: int) -> tuple | None:
    """(latest value, latest date, % change of the latest 3-month average vs
    the 3-month average `months` earlier) - published values only."""
    import pandas as pd
    sel = obs[(obs["series_id"] == series_id) & obs["value"].notna()]
    if sel.empty:
        return None
    m = (sel.assign(m=pd.to_datetime(sel["date"]).dt.to_period("M"))
         .groupby("m")["value"].mean().sort_index())
    last = m.index[-1]
    now = m[(m.index > last - 3)]
    then = m[(m.index > last - 3 - months) & (m.index <= last - months)]
    change = (None if then.empty or then.mean() == 0
              else (now.mean() / then.mean() - 1) * 100.0)
    return float(m.iloc[-1]), last.strftime("%b %Y"), change


def _read(tag: str) -> tuple[str, str]:
    return {"supportive": ("▲ Supportive", GOOD), "headwind": ("▼ Headwind", BAD),
            "neutral": ("● Neutral", NEUTRAL)}[tag]


def build_brief() -> dict:
    """Everything the email says, as plain data (also what the tests check)."""
    import pandas as pd

    from .store import read_events, read_observations

    fc_path = REPO_ROOT / "docs" / "data" / "forecast.json"
    if not fc_path.exists():
        raise RuntimeError("email brief: docs/data/forecast.json missing - run "
                           "`lbl-tracker forecast` first")
    fc = json.loads(fc_path.read_text())
    dash_path = REPO_ROOT / "docs" / "data" / "dashboard.json"
    dash = json.loads(dash_path.read_text()) if dash_path.exists() else {}
    today = fc["generated_at"][:10]
    import datetime as _dt
    nice = _dt.date.fromisoformat(today).strftime("%-d %b %Y")
    brief = {"date": nice, "halves": [], "signals": [], "news": [], "bottom_line": []}

    # ---- forecast rows with last year alongside ---------------------------
    from .analytics.forecast import previous_snapshot
    for f in fc["forecasts"]:
        q, pcp = f["forecast"], f["same_half_last_year"]
        prev = previous_snapshot(f["fiscal_half"], today)
        brief["halves"].append({
            "fiscal_half": f["fiscal_half"], "period": _half_words(f["fiscal_half"]),
            "reports": _result_month(f["fiscal_half"]),
            "guided": f.get("guidance"), "pcp_label": pcp["fiscal_half"],
            "rows": [{"name": name, "p10": q[k]["p10"], "p50": q[k]["p50"],
                      "p90": q[k]["p90"], "pcp": pcp.get(k),
                      "chg_pct": _pct_change(q[k]["p50"], pcp.get(k)),
                      "prev_p50": (prev or {}).get(k)}
                     for k, name in (("group_rev", "Revenue"), ("pbt", "Profit before tax"),
                                     ("npat", "NPAT"))],
            "prev_date": (prev or {}).get("date"),
            "sens": f["sensitivities"], "assumptions": f["assumptions"]})

    # ---- the two-sentence answer -------------------------------------------
    statements = {g["fiscal_half"]: g for g in fc["guidance_record"]
                  if g.get("basis") == "statement" and g["metric"] == "group_rev"}
    for h in brief["halves"]:
        rev, pbt = h["rows"][0], h["rows"][1]
        if h["guided"]:
            g = h["guided"]
            s = (f"{_fy(h['fiscal_half'])} ({h['period']}, reports {h['reports']}): the company has "
                 f"guided revenue to A${g['low'] / 1e6:.1f}–{g['high'] / 1e6:.1f}m")
        else:
            s = (f"{_fy(h['fiscal_half'])} ({h['period']}, reports {h['reports']}): we estimate "
                 f"revenue of A${_m(rev['p50'])}m (range {_m(rev['p10'])}–{_m(rev['p90'])})")
        if rev["chg_pct"] is not None:
            s += f", {abs(rev['chg_pct']):.0f}% {'below' if rev['chg_pct'] < 0 else 'above'} " \
                 f"{h['pcp_label']}'s A${_m(rev['pcp'])}m"
        s += (f". We estimate profit before tax of A${_m(pbt['p50'])}m "
              f"(range {_m(pbt['p10'])}–{_m(pbt['p90'])}) against A${_m(pbt['pcp'])}m a year earlier.")
        st = statements.get(h["fiscal_half"])
        if st and not h["guided"]:
            v = st["low"]
            where = ("above our range" if v > rev["p90"] else
                     "below our range" if v < rev["p10"] else
                     "near the top of our range" if v > rev["p50"] + 0.6 * (rev["p90"] - rev["p50"]) else
                     "near the bottom of our range" if v < rev["p50"] - 0.6 * (rev["p50"] - rev["p10"]) else
                     "close to our estimate")
            s += (f" Management has said it expects about A${st['low'] / 1e6:.1f}m, "
                  f"which is {where}")
            prior = brief["halves"][brief["halves"].index(h) - 1] if brief["halves"].index(h) else None
            if prior and prior["guided"] and v > rev["p50"]:
                s += (f"; our estimate builds up from the weak {prior['fiscal_half']} level, "
                      f"theirs assumes a full recovery")
            s += "."
        brief["bottom_line"].append(s)
    first = brief["halves"][0]
    a = first["assumptions"]
    brief["swing"] = (
        f"The {first['fiscal_half']} profit range is wide mainly because Products gross margin "
        f"was {a['products_margin_pct_range'][0]:.0f}% and {a['products_margin_pct_range'][1]:.0f}% "
        f"in the last two halves. Each 5 points of Products margin is worth about "
        f"A${first['sens']['products_margin_5pts_pbt'] / 1e6:.1f}m of profit; each A$1m of revenue "
        f"about A${first['sens']['revenue_1m_pbt'] / 1e6:.1f}m.")

    # ---- what the outside data says ----------------------------------------
    target = fc["forecasts"][-1]["fiscal_half"]
    for i in fc["indicators"]:
        if i["fiscal_half"] != target or i["value"] is None:
            continue
        # Tag on the reading itself (a +20% year reads as supportive to anyone);
        # the model separately weighs each against its own history.
        floor = 3 if i["name"] == "weir_orders" else 5
        tag = ("neutral" if abs(i["value"]) < floor
               else "supportive" if i["value"] > 0 else "headwind")
        unit = "% a year" if i["name"] == "weir_orders" else "% on a year ago"
        brief["signals"].append({"group": f"Services demand, leading {target}",
                                 "name": i["label"], "reading": f"{i['value']:+.0f}{unit}",
                                 "tag": tag})
    obs = read_observations()
    cost_rows = [
        ("census.tungsten_carbide.unit_value_usd", "Tungsten carbide import price", "US$/kg",
         6, "Products margin", True),
        ("fred.diesel_usgulf_usd", "Diesel (US Gulf benchmark)", "US$/gal",
         12, "miners' maintenance budgets", True),
        ("rba.audusd_monthly", "AUD/USD", "", 6, "export pricing", True),
    ]
    for sid, name, unit, months, what, up_is_bad in cost_rows:
        got = _series_change(obs, sid, months)
        if not got:
            continue
        val, when, chg = got
        if chg is None:
            tag = "neutral"
        elif abs(chg) < (3 if sid.startswith("rba") else 10):
            tag = "neutral"
        else:
            tag = "headwind" if (chg > 0) == up_is_bad else "supportive"
        span = "6 months" if months == 6 else "a year"
        reading = (f"{val:,.2f} {unit}".strip() + f" ({when})"
                   + ("" if chg is None else f", {chg:+.0f}% over {span}"))
        brief["signals"].append({"group": "Costs and pricing", "name": name,
                                 "reading": reading, "tag": tag, "what": what})
    for sid, name, unit in (("emeco.utilisation_pct", "Emeco fleet utilisation", "%"),
                            ("mitchell.avg_operating_rigs", "Mitchell Services rigs working", "")):
        sel = obs[(obs["series_id"] == sid) & obs["value"].notna()].sort_values("date")
        sel = sel.drop_duplicates("value", keep="first") if len(sel) else sel
        if len(sel):
            last = sel.iloc[-1]
            prior = sel.iloc[-2]["value"] if len(sel) > 1 else None
            reading = f"{last['value']:.0f}{unit} ({pd.Timestamp(last['date']).strftime('%b %Y')})"
            tag = "neutral"
            if prior is not None:
                reading += f", was {prior:.0f}{unit}"
                tag = ("supportive" if last["value"] > prior * 1.02 else
                       "headwind" if last["value"] < prior * 0.98 else "neutral")
            brief["signals"].append({"group": "Mining-services peers", "name": name,
                                     "reading": reading, "tag": tag})
    tags = [s["tag"] for s in brief["signals"]]
    brief["signal_tally"] = {t: tags.count(t) for t in ("supportive", "neutral", "headwind")}

    # ---- from the company since the last brief -----------------------------
    ann = read_events("announcements")
    if len(ann):
        ann = ann[ann["ticker"] == "LBL"].copy()
        ann["day"] = pd.to_datetime(ann["date"].astype(str).str[:10])
        recent = ann[ann["day"] >= pd.Timestamp(today) - pd.Timedelta(days=45)]
        recent = recent[[not any(k in str(h).lower() for k in ADMIN_HEADLINES)
                         for h in recent["headline"]]]
        notes = {}
        disc = read_events("lbl_disclosures")
        if len(disc):
            notes.update({r["id"]: r["summary"] for _, r in disc.iterrows() if r.get("summary")})
        ext = read_events("announcement_extractions")
        if len(ext):
            for _, r in ext[ext["ticker"] == "LBL"].iterrows():
                try:
                    note = json.loads(r["extraction"]).get("other_segment_note")
                except (TypeError, ValueError):
                    note = None
                # skip notes that only describe the document, not the business
                if note and r["id"] not in notes and not note.lower().startswith("the announcement"):
                    notes[r["id"]] = note
        for _, r in recent.sort_values("day", ascending=False).head(4).iterrows():
            brief["news"].append({"date": r["day"].strftime("%d %b"),
                                  "headline": r["headline"], "url": r["url"],
                                  "sensitive": bool(r.get("market_sensitive", False)),
                                  "note": notes.get(r["id"])})

    # ---- technology, in one line -------------------------------------------
    tech = dash.get("pulses", {}).get("technology", {})
    deals = [d for d in tech.get("deals", []) if d["deal"] != "unnamed"]
    words = {"lead": "in discussion", "trial": "on trial", "agreement": "agreement signed",
             "cell_ordered": "cell ordered", "commissioned": "cell operating",
             "recurring": "paying recurring fees"}
    per_party = {}
    for d in deals:
        per_party[d["counterparty"]] = per_party.get(d["counterparty"], 0) + 1

    def _deal_name(d):
        n = d["deal"].rsplit("-", 1)[-1]
        return (f"{d['counterparty']} cell {n}" if per_party[d["counterparty"]] > 1
                else str(d["counterparty"]))

    brief["technology"] = "; ".join(
        f"{_deal_name(d)} – {words.get(d['stage'], d['stage'])}"
        + (f" (A${d['value_aud'] / 1e6:.1f}m)" if _num(d.get("value_aud")) else "")
        for d in sorted(deals, key=lambda d: d["deal"])) or None
    sched = [s for f in fc["forecasts"] for s in f.get("scheduled_technology", [])]
    if sched:
        s = sched[0]
        brief["technology_assumed"] = (
            f"Forecast assumes a {float(s['probability']) * 100:.0f}% chance of an "
            f"A${float(s['revenue_aud']) / 1e6:.1f}m cell delivery in {s['fiscal_half']} (our assumption).")

    # ---- data health, grouped ----------------------------------------------
    fresh = dash.get("freshness", [])
    blocked = sorted({f["label"].split(",")[0] for f in fresh if f["status"] == "BLOCKED"})
    stale = [f["label"] for f in fresh if f["status"] == "STALE"]
    waiting = sorted({f["label"].split(" (")[0].split(" organic")[0].split(" order")[0]
                      + (" order intake" if "order" in f["label"] else "")
                      for f in fresh if f["status"] == "NO DATA"})
    bits = []
    if stale:
        bits.append("stale: " + ", ".join(stale))
    if blocked:
        bits.append("blocked by publisher: " + ", ".join(blocked) + " (not a forecast input)")
    if waiting:
        bits.append("no data yet: " + ", ".join(waiting))
    brief["data_health"] = "; ".join(bits) if bits else "all sources current"
    brief["data_ok"] = not stale

    m = fc["metrics"]
    brief["track_record"] = (
        f"How much to trust this: over {m['group_revenue']['n']} past halves, forecasts made "
        f"six months ahead missed revenue by {m['group_revenue']['model']}% and profit before "
        f"tax by A${m['pbt']['model']}m on average.")
    pbt = first["rows"][1]
    brief["subject"] = (f"LBL: {first['fiscal_half']} PBT est. A${_m(pbt['p50'])}m "
                        f"({_m(pbt['p10'])}–{_m(pbt['p90'])}) vs A${_m(pbt['pcp'])}m last year"
                        f" · reports {first['reports']}")
    return brief


def render() -> tuple[str, str, str]:
    """Return (subject, text_body, html_body)."""
    b = build_brief()
    dash_url = cfg("dashboard", "url", default="").rstrip("/")

    # ---- plain text --------------------------------------------------------
    lines = ["LASERBOND (ASX:LBL) BRIEF", "", "BOTTOM LINE"]
    lines += [f"- {s}" for s in b["bottom_line"]] + [f"- {b['swing']}", ""]
    lines.append("FORECAST (A$m; median, range in brackets, last year after 'vs')")
    for h in b["halves"]:
        tag = "company-guided revenue" if h["guided"] else "our estimate"
        lines.append(f"  {h['fiscal_half']} - {tag}")
        for r in h["rows"]:
            chg = "" if r["chg_pct"] is None else f" ({r['chg_pct']:+.0f}%)"
            lines.append(f"    {r['name']:<18} {_m(r['p50']):>5}  [{_m(r['p10'])} to {_m(r['p90'])}]"
                         f"  vs {_m(r['pcp'])}{chg}")
    lines.append("")
    if b["news"]:
        lines.append("FROM THE COMPANY (last 45 days)")
        for n in b["news"]:
            lines.append(f"  {n['date']}  {n['headline']}" + (" [price sensitive]" if n["sensitive"] else ""))
            if n["note"]:
                lines.append(f"          {n['note']}")
        lines.append("")
    t = b["signal_tally"]
    lines.append(f"OUTSIDE DATA ({t['supportive']} supportive, {t['neutral']} neutral, "
                 f"{t['headwind']} headwind)")
    for s in b["signals"]:
        lines.append(f"  {_read(s['tag'])[0]:<13} {s['name']}: {s['reading']}")
    lines.append("")
    if b["technology"]:
        lines.append(f"TECHNOLOGY LICENSING: {b['technology']}. {b.get('technology_assumed', '')}")
    lines += ["", b["track_record"], f"Data: {b['data_health']}.", ""]
    if dash_url:
        lines += [f"Charts and assumptions: {dash_url}/forecast.html",
                  f"All indicators: {dash_url}/"]
    text = "\n".join(lines)

    # ---- html --------------------------------------------------------------
    cell = f"padding:6px 0 6px 10px;font-size:13px;color:{INK2};text-align:right;white-space:nowrap;"
    head = f"padding:0 0 4px 10px;font-size:10px;color:{MUTED};text-align:right;font-weight:600;"
    fc_html = ""
    for h in b["halves"]:
        tag = ("revenue guided by the company" if h["guided"] else "our estimate, no guidance")
        rows = ""
        for r in h["rows"]:
            chg = r["chg_pct"]
            chg_html = ("—" if chg is None else
                        f'<span style="color:{GOOD if chg >= 0 else BAD};font-weight:700;">'
                        f'{"▲" if chg >= 0 else "▼"} {abs(chg):.0f}%</span>')
            moved = ""
            if r["prev_p50"] is not None and abs(r["p50"] - r["prev_p50"]) >= 50000:
                moved = (f'<div style="font-size:10px;color:{MUTED};">was {_m(r["prev_p50"])} '
                         f'on {_esc(h["prev_date"])}</div>')
            rows += (f'<tr><td style="padding:6px 0;font-size:13px;color:{INK};">{_esc(r["name"])}</td>'
                     f'<td style="{cell}"><b style="color:{INK};font-size:15px;">{_m(r["p50"])}</b>{moved}</td>'
                     f'<td style="{cell}">{_m(r["p10"])} – {_m(r["p90"])}</td>'
                     f'<td style="{cell}">{_m(r["pcp"])}</td>'
                     f'<td style="{cell}">{chg_html}</td></tr>')
        fc_html += (
            f'<div style="font-size:13px;font-weight:700;color:{INK};padding-top:8px;">'
            f'{_esc(h["fiscal_half"])} <span style="font-weight:400;color:{MUTED};font-size:12px;">'
            f'· {_esc(h["period"])} · reports {_esc(h["reports"])} · {tag}</span></div>'
            f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
            f'style="border-bottom:1px solid {HAIRLINE};margin-bottom:6px;">'
            f'<tr><td></td><td style="{head}">ESTIMATE</td><td style="{head}">LIKELY RANGE</td>'
            f'<td style="{head}">{_esc(h["pcp_label"])} ACTUAL</td><td style="{head}">CHANGE</td></tr>'
            f'{rows}</table>')
    fc_html += (f'<div style="font-size:11px;color:{MUTED};">A$m. The range covers the middle 80% '
                f'of simulated outcomes.</div>')

    bl_html = "".join(f'<div style="font-size:14px;line-height:1.5;color:{INK};padding:4px 0;">'
                      f'{_esc(s)}</div>' for s in b["bottom_line"])
    bl_html += (f'<div style="font-size:13px;line-height:1.5;color:{INK2};padding:6px 0 0 0;">'
                f'{_esc(b["swing"])}</div>')

    news_html = ""
    for n in b["news"]:
        flag = (f' <span style="font-size:10px;font-weight:700;color:{SERIOUS};">PRICE SENSITIVE</span>'
                if n["sensitive"] else "")
        note = (f'<div style="font-size:12px;color:{INK2};line-height:1.45;">{_esc(n["note"])}</div>'
                if n["note"] else "")
        news_html += (f'<div style="padding:5px 0;"><span style="font-size:12px;color:{MUTED};">'
                      f'{_esc(n["date"])}</span> &nbsp;<a href="{_esc(n["url"])}" '
                      f'style="font-size:13px;color:{BLUE};text-decoration:none;font-weight:600;">'
                      f'{_esc(n["headline"])}</a>{flag}{note}</div>')

    sig_html, group = "", None
    for s in b["signals"]:
        if s["group"] != group:
            group = s["group"]
            sig_html += (f'<tr><td colspan="3" style="padding:9px 0 2px 0;font-size:10px;'
                         f'font-weight:700;letter-spacing:.05em;color:{MUTED};">'
                         f'{_esc(group.upper())}</td></tr>')
        label, color = _read(s["tag"])
        sig_html += (f'<tr><td style="padding:4px 0;font-size:13px;color:{INK};">{_esc(s["name"])}</td>'
                     f'<td style="padding:4px 0 4px 10px;font-size:12px;color:{INK2};">{_esc(s["reading"])}</td>'
                     f'<td style="padding:4px 0 4px 10px;font-size:12px;font-weight:700;color:{color};'
                     f'text-align:right;white-space:nowrap;">{label}</td></tr>')
    t = b["signal_tally"]
    sig_html = (f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0">'
                f'{sig_html}</table>'
                f'<div style="font-size:11px;color:{MUTED};padding-top:6px;">Supportive / headwind '
                f'is the direction for LaserBond. Only the Services indicators feed the forecast; '
                f'the rest is context.</div>')

    tech_html = ""
    if b["technology"]:
        tech_html = (f'<div style="font-size:13px;color:{INK2};line-height:1.5;">{_esc(b["technology"])}.'
                     f' {_esc(b.get("technology_assumed", ""))}</div>')

    chart = (f'<tr><td style="padding:14px 28px 0 28px;"><a href="{_esc(dash_url)}/forecast.html">'
             f'<img src="{_esc(dash_url)}/img/forecast_pbt.png" width="544" alt="Profit before tax: '
             f'past forecasts against reported results, and the current ranges" '
             f'style="width:100%;max-width:544px;border:1px solid {HAIRLINE};border-radius:6px;"></a>'
             f'</td></tr>' if dash_url else "")
    buttons = (f'<a href="{_esc(dash_url)}/forecast.html" style="display:inline-block;padding:9px 16px;'
               f'background:{BLUE};color:#ffffff;text-decoration:none;border-radius:7px;font-size:13px;'
               f'font-weight:600;">Charts and assumptions</a> &nbsp; <a href="{_esc(dash_url)}/" '
               f'style="font-size:13px;color:{BLUE};">all indicators</a>' if dash_url else "")
    health_color = MUTED if b["data_ok"] else SERIOUS

    html_body = f"""<!doctype html><html><head><meta charset="utf-8"></head>
<body style="margin:0;padding:0;background:#f0efec;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#f0efec;padding:18px 0;"><tr><td align="center">
<table role="presentation" width="600" cellpadding="0" cellspacing="0"
  style="background:{SURFACE};border:1px solid {HAIRLINE};border-radius:12px;
  font-family:-apple-system,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;">
<tr><td style="padding:22px 28px 0 28px;">
  <div style="font-size:12px;color:{MUTED};">LaserBond (ASX:LBL) brief · {_esc(b["date"])}</div>
</td></tr>
{_section("Bottom line", bl_html)}
{_section("Forecast", fc_html)}
{chart}
{_section("From the company", news_html, "last 45 days") if news_html else ""}
{_section("What the outside data says", sig_html,
          f"{t['supportive']} supportive · {t['neutral']} neutral · {t['headwind']} headwind")}
{_section("Technology licensing", tech_html) if tech_html else ""}
<tr><td style="padding:18px 28px 6px 28px;">{buttons}</td></tr>
<tr><td style="padding:10px 28px 22px 28px;">
  <div style="font-size:11px;color:{INK2};line-height:1.5;">{_esc(b["track_record"])}</div>
  <div style="font-size:11px;color:{health_color};line-height:1.5;padding-top:4px;">Data: {_esc(b["data_health"])}.</div>
</td></tr>
</table></td></tr></table></body></html>"""
    return b["subject"], text, html_body


def send() -> None:
    env = _require_env()
    subject, text, html_body = render()
    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = env["SMTP_FROM"]
    recipients = [r.strip() for r in env["SMTP_TO"].split(",") if r.strip()]
    msg["To"] = ", ".join(recipients)
    msg.attach(MIMEText(text, "plain"))
    msg.attach(MIMEText(html_body, "html"))
    port = int(env["SMTP_PORT"])
    with smtplib.SMTP(env["SMTP_HOST"], port, timeout=60) as server:
        server.ehlo()
        if port != 465:
            server.starttls()
            server.ehlo()
        server.login(env["SMTP_USER"], env["SMTP_PASSWORD"])
        server.sendmail(env["SMTP_FROM"], recipients, msg.as_string())
    log.info("email brief sent to %s", recipients)
