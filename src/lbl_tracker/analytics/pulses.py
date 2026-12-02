"""Monthly pulse composites (-100..+100) from stored observations.

Method (documented, deterministic, no data invention):
  1. Each component series is reduced to a monthly series using only the
     months in which the source actually published (mean of observations
     within the month; quarterly values sit in their quarter-end month).
  2. Each monthly point is z-scored against a 5-year trailing window of
     that same series (config zscore.window_months), requiring
     zscore.min_history_months of prior observations; earlier points get
     no score (NO DATA, never an invented baseline).
  3. z is clipped at +/- zscore.clip_sigma and scaled to [-100, 100].
  4. A pulse month combines each component's most recent scored month
     within its max_stale_months (frequency alignment, not backfill:
     the underlying store is untouched). Weights renormalise over the
     components that are present; if less than half the configured weight
     is present, the pulse is NULL for that month.

Technology Pipeline is intentionally not a composite: it is an event
table summarised as facts.
"""
from __future__ import annotations

import json
import logging
import re
from pathlib import Path

import numpy as np
import pandas as pd

from ..config import REPO_ROOT, cfg
from ..store import read_events, read_observations

log = logging.getLogger("lbl_tracker.pulses")

PULSES_PARQUET = "data/parquet/pulses.parquet"


def monthly_series(obs: pd.DataFrame, series_id: str) -> pd.Series:
    sel = obs[(obs["series_id"] == series_id) & obs["value"].notna()]
    if sel.empty:
        return pd.Series(dtype=float)
    monthly = (sel.assign(month=pd.to_datetime(sel["date"]).dt.to_period("M"))
               .groupby("month")["value"].mean())
    monthly.index = monthly.index.to_timestamp("M")
    return monthly.sort_index()


def zscore(series: pd.Series) -> pd.DataFrame:
    """Rolling z per observed month. Columns: value, z, score.

    min_history_months is a TIME requirement: for sparser-than-monthly
    series (quarterly), the minimum observation count inside the window is
    scaled by the series' median spacing, so a quarterly series needs
    ~8 quarters rather than an impossible 24 monthly points."""
    window = int(cfg("zscore", "window_months", default=60))
    min_hist = int(cfg("zscore", "min_history_months", default=24))
    clip = float(cfg("zscore", "clip_sigma", default=2.5))
    if series.empty:
        return pd.DataFrame(columns=["value", "z", "score"],
                            index=pd.DatetimeIndex([]))
    if len(series) > 3:
        spacing = max(1.0, float(series.index.to_series().diff()
                                 .dt.days.dropna().median()) / 30.44)
    else:
        spacing = 1.0
    min_periods = max(6, int(round(min_hist / spacing)))
    roll = series.rolling(window=pd.Timedelta(days=int(window * 30.44)),
                          min_periods=min_periods)
    mean, std = roll.mean(), roll.std()
    z = (series - mean) / std.replace(0.0, np.nan)
    score = z.clip(-clip, clip) / clip * 100.0
    return pd.DataFrame({"value": series, "z": z, "score": score})


def compute_pulse(name: str, obs: pd.DataFrame,
                  as_of=None) -> tuple[pd.DataFrame, list[dict]]:
    """Return (monthly pulse frame, latest-month attribution)."""
    spec = cfg("pulses", name)
    if not spec:
        raise KeyError(f"pulse {name!r} not in config")
    components = spec["components"]

    scored = {}
    for comp in components:
        scored[comp["series"]] = zscore(monthly_series(obs, comp["series"]))

    # Month range: from the earliest scored month to the latest.
    all_months = sorted({m for df in scored.values() for m in df.index[df["score"].notna()]})
    if not all_months:
        empty = pd.DataFrame(columns=["month", "pulse", "value", "weight_available"])
        return empty, [{"series": c["series"], "label": c.get("label", c["series"]),
                        "status": "NO DATA"} for c in components]

    # Only completed calendar months are scored: daily series (AUD/USD) used
    # to open the running month after one print, so the headline "latest
    # month" was a month with a single day of one input.
    last_complete = (pd.Timestamp(as_of) if as_of is not None
                     else pd.Timestamp.now(tz="UTC").tz_localize(None))
    last_complete = (last_complete.to_period("M") - 1).to_timestamp("M")
    end = min(pd.Timestamp(all_months[-1]), last_complete)
    if end < pd.Timestamp(all_months[0]):
        end = pd.Timestamp(all_months[0])
    months = pd.period_range(all_months[0], end, freq="M").to_timestamp("M")
    total_weight = sum(c["weight"] for c in components)
    rows, attribution = [], []
    for month in months:
        parts = []
        for comp in components:
            df = scored[comp["series"]]
            valid = df[(df.index <= month) & df["score"].notna()]
            if valid.empty:
                continue
            last = valid.iloc[-1]
            stale = (month.to_period("M") - valid.index[-1].to_period("M")).n
            if stale > comp["max_stale_months"]:
                continue
            sign = -1.0 if comp.get("invert") else 1.0
            parts.append({
                "series": comp["series"], "label": comp.get("label", comp["series"]),
                "weight": comp["weight"], "score": float(last["score"]) * sign,
                "raw_score": float(last["score"]), "z": float(last["z"]),
                "value": float(last["value"]), "stale_months": int(stale),
                "as_of": valid.index[-1].date().isoformat(),
                "inverted": bool(comp.get("invert", False)),
            })
        weight_avail = sum(p["weight"] for p in parts)
        if weight_avail >= 0.5 * total_weight:
            value = sum(p["score"] * p["weight"] for p in parts) / weight_avail
        else:
            value = np.nan
        rows.append({"month": month, "pulse": name, "value": value,
                     "weight_available": weight_avail / total_weight})
        if month == months[-1]:
            scored_month = not np.isnan(value)
            for comp in components:
                part = next((p for p in parts if p["series"] == comp["series"]), None)
                if part:
                    part = dict(part)
                    # Below the availability threshold the month has no pulse,
                    # so no input "contributes" to it.
                    part["weight_used"] = (part["weight"] / weight_avail
                                           if scored_month else None)
                    part["contribution"] = (part["score"] * part["weight"] / weight_avail
                                            if scored_month else None)
                    attribution.append(part)
                else:
                    attribution.append({"series": comp["series"],
                                        "label": comp.get("label", comp["series"]),
                                        "weight": comp["weight"], "status": "NO DATA"})
    return pd.DataFrame(rows), attribution


STAGES = ["lead", "trial", "agreement", "cell_ordered", "commissioned", "recurring"]
_ORDINALS = {"second": 2, "2nd": 2, "third": 3, "3rd": 3, "fourth": 4, "4th": 4,
             "fifth": 5, "5th": 5}


def deal_key(counterparty, description) -> str:
    """Identify the DEAL an extracted event belongs to. The same agreement
    is restated in every later announcement (results, AGM, trading update),
    so events are grouped by counterparty plus the ordinal the text uses
    ("second licensing agreement" -> deal 2; no ordinal -> deal 1).
    Unnamed prospects all fall into one 'unnamed' bucket."""
    name = re.sub(r"[^a-z0-9]+", " ", str(counterparty or "").lower()).strip()
    name = re.sub(r"\b(inc|ltd|limited|pty|group|corporation|corp)\b", "", name).strip()
    if not name or name in ("none", "nan", "null"):
        return "unnamed"
    text = str(description or "").lower()
    ordinal = 1
    for word, n in _ORDINALS.items():
        if re.search(rf"\b{word}\b", text):
            ordinal = max(ordinal, n)
    return f"{name.replace(' ', '-')}-{ordinal}"


def technology_deals(events: pd.DataFrame, as_of=None) -> pd.DataFrame:
    """One row per deal: furthest stage reached, first/last mention, and the
    largest dollar value stated for it (a value restated in five documents
    is still one value)."""
    cols = ["deal", "counterparty", "stage", "first_seen", "last_seen",
            "value_aud", "recognised_aud", "mentions", "description"]
    if events.empty:
        return pd.DataFrame(columns=cols)
    ev = events.copy()
    ev["date"] = pd.to_datetime(ev["date"])
    if as_of is not None:
        ev = ev[ev["date"] <= as_of]
    if ev.empty:
        return pd.DataFrame(columns=cols)
    ev["deal"] = [deal_key(c, d) for c, d in zip(ev["counterparty"], ev["description"])]
    ev["rank"] = ev["stage"].map({s: i for i, s in enumerate(STAGES)})
    rows = []
    for deal, grp in ev.groupby("deal"):
        grp = grp.sort_values(["rank", "date"])
        top = grp.dropna(subset=["rank"]).iloc[-1] if grp["rank"].notna().any() else grp.iloc[-1]
        value = pd.to_numeric(grp["value_aud"], errors="coerce").max()
        recognised = pd.to_numeric(grp["recognised_aud"], errors="coerce").max()
        rows.append({"deal": deal, "counterparty": top["counterparty"],
                     "stage": top["stage"], "first_seen": grp["date"].min(),
                     "last_seen": grp["date"].max(),
                     "value_aud": None if pd.isna(value) else float(value),
                     "recognised_aud": None if pd.isna(recognised) else float(recognised),
                     "mentions": int(len(grp)),
                     "description": grp.sort_values("date").iloc[-1]["description"]})
    return pd.DataFrame(rows, columns=cols)


def technology_pipeline() -> dict:
    """Facts from the LBL Technology event table - never scored.

    Counts are DEALS at their furthest stage, not announcement mentions:
    until 2026-12 every restatement was counted (2 Komatsu agreements
    showed as 6, one $2.4m contract as $7.2m)."""
    events = read_events("lbl_technology_events")
    stages = STAGES
    if events.empty:
        return {"available": False, "stages": stages, "events": [],
                "note": "No classified Technology events yet (needs announcement "
                        "ingest + OPENAI_API_KEY)."}
    events = events.copy()
    events["date"] = pd.to_datetime(events["date"])
    now = events["date"].max()
    six_months_ago = now - pd.DateOffset(months=6)
    deals = technology_deals(events)
    prior = technology_deals(events, as_of=six_months_ago)

    def stage_counts(frame) -> dict:
        return {s: int((frame["stage"] == s).sum()) for s in stages}

    counts_now, counts_prior = stage_counts(deals), stage_counts(prior)
    contracted = deals[deals["stage"].isin(
        ["agreement", "cell_ordered", "commissioned", "recurring"])]
    contracted_total = float(pd.to_numeric(contracted["value_aud"], errors="coerce").sum())
    recognised_total = float(pd.to_numeric(contracted["recognised_aud"],
                                           errors="coerce").sum())
    return {
        "available": True,
        "stages": stages,
        "basis": "deals at furthest stage reached (restatements not double-counted)",
        "stage_counts": counts_now,
        "stage_counts_6m_ago": counts_prior,
        "stage_deltas_6m": {s: counts_now[s] - counts_prior[s] for s in stages},
        "contracted_value_aud_where_stated": contracted_total,
        "recognised_aud_where_stated": recognised_total,
        "contracted_unrecognised_aud_where_stated": contracted_total - recognised_total,
        "deals": deals.sort_values("last_seen", ascending=False)
                      .assign(first_seen=lambda d: d["first_seen"].dt.date.astype(str),
                              last_seen=lambda d: d["last_seen"].dt.date.astype(str))
                      .to_dict("records"),
        "events": events.sort_values("date", ascending=False)
                        .head(50)
                        .assign(date=lambda d: d["date"].dt.date.astype(str))
                        .to_dict("records"),
    }


def compute_all(write: bool = True) -> dict:
    obs = read_observations()
    result = {"pulses": {}, "attribution": {}, "technology": technology_pipeline()}
    frames = []
    for name in cfg("pulses", default={}):
        frame, attribution = compute_pulse(name, obs)
        frames.append(frame)
        result["attribution"][name] = attribution
        if len(frame):
            # The headline is the LATEST month, scored or not: if it fell below
            # the availability threshold it is NO DATA - never the last scored
            # value carried forward (that would be a silent forward-fill).
            latest = frame.tail(1).iloc[0]
            scored = frame.dropna(subset=["value"]).tail(1)
            result["pulses"][name] = {
                "title": cfg("pulses", name, "title", default=name),
                "latest_month": latest["month"].date().isoformat(),
                "latest_value": (None if pd.isna(latest["value"])
                                 else round(float(latest["value"]), 1)),
                "weight_available": round(float(latest["weight_available"]), 3),
                "last_scored_month": (scored["month"].iloc[0].date().isoformat()
                                      if len(scored) else None),
                "history": [
                    {"month": r["month"].date().isoformat(),
                     "value": (None if pd.isna(r["value"]) else round(float(r["value"]), 2))}
                    for r in frame.to_dict("records")],
            }
        else:
            result["pulses"][name] = {
                "title": cfg("pulses", name, "title", default=name),
                "latest_month": None, "latest_value": None,
                "weight_available": 0.0, "last_scored_month": None, "history": [],
            }
    if write and frames:
        out = pd.concat(frames, ignore_index=True)
        path = REPO_ROOT / PULSES_PARQUET
        path.parent.mkdir(parents=True, exist_ok=True)
        out.to_parquet(path, index=False)
    if write:
        json_path = REPO_ROOT / "docs" / "data" / "pulses.json"
        json_path.parent.mkdir(parents=True, exist_ok=True)
        json_path.write_text(json.dumps(result, indent=1, default=str))
    return result
