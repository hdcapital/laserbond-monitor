"""Half-year earnings forecast for LaserBond with a walk-forward track record.

What this does, in order:

1. REVENUE by segment for the next two unreported halves, as it could have
   been forecast at the START of each half (six months before it ends):
     * Services   - last half grown by a one-slope model on an equal-weight
                    composite of leading indicators (config forecast.services_leads)
     * Products   - the last reported half (no indicator beat this out of
                    sample; see docs/forecast.html)
     * Technology - recurring run-rate + scheduled cell deliveries
                    (data/manual/lbl_tech_schedule.csv)
2. EARNINGS bridge: revenue x segment gross margin - operating cost run-rate
   + associate share -> EBITDA -> PBT -> NPAT, simulated so the output is a
   RANGE (P10/P50/P90), never a point.
3. GUIDANCE overlay: when management has guided the half
   (data/manual/lbl_guidance.csv) the simulation is conditioned on it; the
   unconditioned "model only" numbers are kept alongside so the model's
   own record stays honest.
4. BACKTEST: every historical half from config forecast.backtest_start is
   forecast using ONLY information dated before that half began (expanding
   window; indicator z-scores, the slope, margins and cost run-rates are all
   re-estimated at each step). Compared with two naive forecasts.

Nothing here writes to the observation store. Inputs are the store plus
LBL's own filed figures (analytics/history.py).
"""
from __future__ import annotations

import json
import logging

import numpy as np
import pandas as pd

from ..config import REPO_ROOT, cfg
from ..store import read_observations
from . import history

log = logging.getLogger("lbl_tracker.forecast")

OUT_JSON = REPO_ROOT / "docs" / "data" / "forecast.json"
GUIDANCE_CSV = REPO_ROOT / "data" / "manual" / "lbl_guidance.csv"
TECH_CSV = REPO_ROOT / "data" / "manual" / "lbl_tech_schedule.csv"


# --------------------------------------------------------------------------
# halves
# --------------------------------------------------------------------------
def next_fiscal_half(label: str) -> str:
    half, yy = label[:2], int(label[2:])
    return f"2H{yy:02d}" if half == "1H" else f"1H{yy + 1:02d}"


def half_end(label: str) -> pd.Timestamp:
    return history.fiscal_half_end(2000 + int(label[2:]), int(label[0]))


def with_future(halves: pd.DataFrame, n: int = 2) -> pd.DataFrame:
    """Append `n` unreported halves (all figures NaN)."""
    rows, label = [], halves["fiscal_half"].iloc[-1]
    for _ in range(n):
        label = next_fiscal_half(label)
        rows.append({"fiscal_half": label, "half_end": half_end(label),
                     "basis": "forecast"})
    out = pd.concat([halves, pd.DataFrame(rows)], ignore_index=True)
    out["half_end"] = pd.to_datetime(out["half_end"])
    return out


# --------------------------------------------------------------------------
# leading indicators
# --------------------------------------------------------------------------
def monthly(obs: pd.DataFrame, series_id: str) -> pd.Series:
    sel = obs[(obs["series_id"] == series_id) & obs["value"].notna()]
    if sel.empty:
        return pd.Series(dtype=float)
    return (sel.assign(m=pd.to_datetime(sel["date"]).dt.to_period("M"))
            .groupby("m")["value"].mean().sort_index())


def lead_feature(series: pd.Series, end_of_half: pd.Timestamp, lead_months: int,
                 kind: str) -> float:
    """Six-month average ending `lead_months` before the half ends.

    kind="yoy":   100*log(window mean / same window a year earlier)
    kind="level": mean of the prints in the window (series is a growth rate)
    Returns NaN when the window is too thin - never interpolated."""
    if series.empty:
        return np.nan
    end = (pd.Timestamp(end_of_half) - pd.DateOffset(months=lead_months)).to_period("M")
    if kind == "level":
        win = series[(series.index > end - 7) & (series.index <= end)]
        return float(win.mean()) if len(win) else np.nan
    win = series[(series.index > end - 6) & (series.index <= end)]
    prior = series[(series.index > end - 18) & (series.index <= end - 12)]
    if len(win) < 2 or len(prior) < 2 or prior.mean() <= 0 or win.mean() <= 0:
        return np.nan
    return float(100.0 * np.log(win.mean() / prior.mean()))


def lead_table(frame: pd.DataFrame, obs: pd.DataFrame) -> pd.DataFrame:
    """One column per configured Services lead, one row per half in `frame`."""
    out = {}
    for spec in cfg("forecast", "services_leads", default=[]):
        s = monthly(obs, spec["series"])
        if spec.get("fx"):
            fx = monthly(obs, spec["fx"])
            s = (s / fx).dropna()          # US$ price -> A$
        lead = 6 + int(spec.get("pub_lag_months", 1))
        out[spec["name"]] = frame["half_end"].map(
            lambda d, s=s, lead=lead, kind=spec["kind"]: lead_feature(s, d, lead, kind))
    return pd.DataFrame(out, index=frame.index)


def composite(leads: pd.DataFrame, min_hist: int = 5) -> pd.Series:
    """Equal-weight mean of each lead's z-score against ITS OWN EARLIER
    values only (expanding window) - the value a reader would have computed
    at the time. NaN until a lead has `min_hist` earlier readings."""
    z = pd.DataFrame(index=leads.index, columns=leads.columns, dtype=float)
    for col in leads:
        x = leads[col]
        for i in range(len(x)):
            hist = x.iloc[:i].dropna()
            if len(hist) >= min_hist and pd.notna(x.iloc[i]) and hist.std() > 0:
                z.iloc[i, z.columns.get_loc(col)] = (x.iloc[i] - hist.mean()) / hist.std()
    return z.mean(axis=1, skipna=True), z


def ridge_slope(x: np.ndarray, y: np.ndarray, lam: float):
    """y ~ a + b*x with the slope shrunk toward zero; returns predict(x)."""
    mu, sd = x.mean(), x.std() or 1.0
    xs = (x - mu) / sd
    b = float(xs @ (y - y.mean()) / (xs @ xs + lam))
    a = float(y.mean())
    return lambda v: a + b * (v - mu) / sd


# --------------------------------------------------------------------------
# point forecasts as of the start of half t (row index t)
# --------------------------------------------------------------------------
def services_point(frame: pd.DataFrame, comp: pd.Series, t: int,
                   base: float | None = None) -> tuple[float, str]:
    """Services revenue for row t from rows < t. `base` overrides the prior
    half's level (used to chain a second forecast onto the first)."""
    prev = base if base is not None else frame["services_rev"].iloc[t - 1]
    if pd.isna(prev):
        return np.nan, "no prior half"
    dl = np.log(frame["services_rev"]).diff()
    train = pd.DataFrame({"c": comp.iloc[:t], "y": dl.iloc[:t]}).dropna()
    min_train = int(cfg("forecast", "min_train_halves", default=5))
    if len(train) < min_train or pd.isna(comp.iloc[t]):
        return float(prev), "last half (indicators unavailable)"
    predict = ridge_slope(train["c"].values, train["y"].values,
                          float(cfg("forecast", "ridge_lambda", default=2.0)))
    return float(prev * np.exp(predict(comp.iloc[t]))), "indicator model"


def tech_baseline(frame: pd.DataFrame, t: int) -> float:
    thr = float(cfg("forecast", "technology", "cell_delivery_threshold_aud",
                    default=1e6))
    past = frame["technology_rev"].iloc[max(0, t - 8):t].dropna()
    small = past[past < thr]
    return float(small.median()) if len(small) else 0.0


def bridge_inputs(frame: pd.DataFrame, t: int) -> dict | None:
    """Margin / cost run-rates knowable at the start of row t: averages of
    the last two reported halves (one of each season)."""
    past = frame.iloc[:t]
    ok = past.dropna(subset=["gross_profit", "ebitda", "group_rev", "pbt"])
    if ok.empty:
        return None
    last = ok.iloc[-2:]
    assoc = last["associate_profit"].fillna(0.0)
    return {
        "gm_group": float((last["gross_profit"] / last["group_rev"]).mean()),
        "opex": float((last["gross_profit"] - (last["ebitda"] - assoc)).mean()),
        "rev_ref": float(last["group_rev"].mean()),
        "assoc": float(assoc.iloc[-1]),
        "below_ebitda": float((last["ebitda"] - last["pbt"]).mean()),
    }


def opex_at(rev, b: dict, variable_share):
    """Operating costs below gross profit. variable_share=0 holds them at
    the run-rate; 1 scales them with revenue. History (rising revenue) fits
    'scales with revenue'; a falling half is where the fixed part bites, so
    the point forecast uses 0.5 and the simulation draws the whole 0..1."""
    return b["opex"] * (1 - variable_share + variable_share * rev / b["rev_ref"])


def pbt_point(rev: float, b: dict) -> float:
    return rev * b["gm_group"] - opex_at(rev, b, 0.5) + b["assoc"] - b["below_ebitda"]


# --------------------------------------------------------------------------
# walk-forward backtest
# --------------------------------------------------------------------------
def backtest(frame: pd.DataFrame, comp: pd.Series) -> pd.DataFrame:
    start_label = cfg("forecast", "backtest_start", default="1H20")
    labels = frame["fiscal_half"].tolist()
    t0 = labels.index(start_label)
    rows = []
    for t in range(t0, len(frame)):
        r = frame.iloc[t]
        if pd.isna(r.get("group_rev")):
            break                                   # unreported halves
        s_model, s_how = services_point(frame, comp, t)
        p_naive = frame["products_rev"].iloc[t - 1]
        t_base = tech_baseline(frame, t)
        g_model = s_model + p_naive + t_base
        b = bridge_inputs(frame, t)
        row = {
            "fiscal_half": r["fiscal_half"],
            "services_actual": r["services_rev"], "services_model": s_model,
            "services_method": s_how,
            "services_naive_last": frame["services_rev"].iloc[t - 1],
            "products_actual": r["products_rev"], "products_model": p_naive,
            "technology_actual": r["technology_rev"], "technology_model": t_base,
            "group_actual": r["group_rev"], "group_model": g_model,
            "group_naive_last": frame["group_rev"].iloc[t - 1],
            "group_naive_yoy": frame["group_rev"].iloc[t - 2],
            "pbt_actual": r["pbt"],
            "pbt_model": pbt_point(g_model, b) if b else np.nan,
            # earnings bridge alone: actual revenue in, run-rate margins/costs
            "pbt_bridge_given_revenue": pbt_point(r["group_rev"], b) if b else np.nan,
            "pbt_naive_last": frame["pbt"].iloc[t - 1],
            "pbt_naive_yoy": frame["pbt"].iloc[t - 2],
            "composite_z": comp.iloc[t],
        }
        rows.append(row)
    return pd.DataFrame(rows)


def _ape(pred: pd.Series, actual: pd.Series) -> pd.Series:
    return ((pred - actual) / actual * 100.0).abs()


def metrics(bt: pd.DataFrame) -> dict:
    """Mean absolute % error (revenue) / mean absolute error A$m (PBT), each
    model against the naive forecasts on the SAME halves."""
    out = {}

    def pair(name, model, naive_cols, actual, pct=True):
        sel = bt.dropna(subset=[model, actual] + naive_cols)
        if sel.empty:
            return
        if pct:
            score = lambda c: round(float(_ape(sel[c], sel[actual]).mean()), 1)  # noqa: E731
            unit = "mean abs % error"
        else:
            score = lambda c: round(float((sel[c] - sel[actual]).abs().mean() / 1e6), 2)  # noqa: E731
            unit = "mean abs error, A$m"
        out[name] = {"n": int(len(sel)), "unit": unit, "model": score(model),
                     **{c.split("_", 1)[1]: score(c) for c in naive_cols},
                     "first": sel["fiscal_half"].iloc[0],
                     "last": sel["fiscal_half"].iloc[-1]}

    ind = bt[bt["services_method"] == "indicator model"]
    if len(ind):
        sel = ind.dropna(subset=["services_model", "services_actual"])
        out["services"] = {
            "n": int(len(sel)), "unit": "mean abs % error",
            "model": round(float(_ape(sel["services_model"], sel["services_actual"]).mean()), 1),
            "naive_last": round(float(_ape(sel["services_naive_last"], sel["services_actual"]).mean()), 1),
            "first": sel["fiscal_half"].iloc[0], "last": sel["fiscal_half"].iloc[-1]}
    sel = bt.dropna(subset=["products_model", "products_actual"])
    out["products"] = {
        "n": int(len(sel)), "unit": "mean abs % error",
        "model": round(float(_ape(sel["products_model"], sel["products_actual"]).mean()), 1),
        "note": "model IS the last-half naive forecast",
        "first": sel["fiscal_half"].iloc[0], "last": sel["fiscal_half"].iloc[-1]}
    pair("group_revenue", "group_model", ["group_naive_last", "group_naive_yoy"],
         "group_actual")
    pair("pbt", "pbt_model", ["pbt_naive_last", "pbt_naive_yoy"], "pbt_actual",
         pct=False)
    pair("pbt_given_revenue", "pbt_bridge_given_revenue",
         ["pbt_naive_last", "pbt_naive_yoy"], "pbt_actual", pct=False)
    return out


# --------------------------------------------------------------------------
# simulation for an unreported half
# --------------------------------------------------------------------------
def _q(arr: np.ndarray) -> dict:
    p10, p50, p90 = np.percentile(arr, [10, 50, 90])
    return {"p10": round(float(p10)), "p50": round(float(p50)),
            "p90": round(float(p90))}


def _last_two(frame: pd.DataFrame, t: int, col: str) -> tuple[float, float] | None:
    vals = frame[col].iloc[:t].dropna()
    if len(vals) < 2:
        return None
    a, b = float(vals.iloc[-2]), float(vals.iloc[-1])
    return (min(a, b), max(a, b))


def load_guidance() -> pd.DataFrame:
    if not GUIDANCE_CSV.exists():
        return pd.DataFrame(columns=["fiscal_half", "metric", "low", "high"])
    return pd.read_csv(GUIDANCE_CSV)


def load_tech_schedule() -> pd.DataFrame:
    if not TECH_CSV.exists():
        return pd.DataFrame(columns=["deal", "fiscal_half", "revenue_aud", "probability"])
    return pd.read_csv(TECH_CSV)


def simulate_half(frame: pd.DataFrame, comp: pd.Series, bt: pd.DataFrame, t: int,
                  services_base: float | None = None,
                  products_base: float | None = None) -> dict:
    label = frame["fiscal_half"].iloc[t]
    n = int(cfg("forecast", "simulations", default=20000))
    rng = np.random.default_rng(int(cfg("forecast", "seed", default=1)) + t)

    s_point, s_how = services_point(frame, comp, t, base=services_base)
    p_point = (products_base if products_base is not None
               else float(frame["products_rev"].iloc[:t].dropna().iloc[-1]))

    # Out-of-sample log errors, drawn as PAIRS so the Services/Products
    # co-movement seen historically is preserved; small jitter because the
    # sample is short.
    err = bt.dropna(subset=["services_model", "products_model"])
    e_s = np.log(err["services_actual"] / err["services_model"]).values
    e_p = np.log(err["products_actual"] / err["products_model"]).values
    idx = rng.integers(0, len(err), n)
    services = s_point * np.exp(e_s[idx] + rng.normal(0, 0.02, n))
    products = p_point * np.exp(e_p[idx] + rng.normal(0, 0.02, n))

    # Technology: a recent no-delivery half, plus any scheduled cell.
    thr = float(cfg("forecast", "technology", "cell_delivery_threshold_aud", default=1e6))
    small = frame["technology_rev"].iloc[max(0, t - 8):t].dropna()
    small = small[small < thr].values
    tech_recurring = rng.choice(small, n) if len(small) else np.zeros(n)
    tech_cells = np.zeros(n)
    sched = load_tech_schedule()
    sched = sched[sched["fiscal_half"] == label]
    for _, d in sched.iterrows():
        tech_cells += (rng.random(n) < float(d["probability"])) * float(d["revenue_aud"])
    technology = tech_recurring + tech_cells

    total = services + products + technology
    model_only = {"services_rev": _q(services), "products_rev": _q(products),
                  "technology_rev": _q(technology), "group_rev": _q(total)}

    # Guidance overlay.
    guide = load_guidance()
    g = guide[(guide["fiscal_half"] == label) & (guide["metric"] == "group_rev")
              & (guide["basis"] == "range")]
    conditioned, keep = None, np.ones(n, dtype=bool)
    if len(g):
        lo, hi = float(g["low"].iloc[-1]), float(g["high"].iloc[-1])
        tol = float(cfg("forecast", "guidance_tolerance_pct", default=2.5)) / 100.0
        # Shift Services and Products together so the simulated median total
        # sits at the guided midpoint, then keep draws inside the range.
        k = 1.0
        for _ in range(6):   # fixed point: the kept draws' median total = midpoint
            total = (services + products) * k + technology
            keep = (total >= lo * (1 - tol)) & (total <= hi * (1 + tol))
            ref = np.median(total[keep]) if keep.sum() >= 500 else np.median(total)
            k *= ((lo + hi) / 2.0) / ref
        services, products = services * k, products * k
        total = services + products + technology
        keep = (total >= lo * (1 - tol)) & (total <= hi * (1 + tol))
        conditioned = {"low": lo, "high": hi, "scale_applied": round(float(k), 3),
                       "model_only_median_vs_guidance_mid_pct":
                           round(float(model_only["group_rev"]["p50"] / ((lo + hi) / 2) - 1) * 100, 1),
                       "issued": str(g["issued"].iloc[-1]),
                       "source_url": str(g["source_url"].iloc[-1])}
        if keep.sum() < 500:
            keep = np.ones(n, dtype=bool)
            conditioned["note"] = "too few draws inside the guided range; not filtered"
    services, products, technology, total = (a[keep] for a in
                                              (services, products, technology, total))
    tech_cells, tech_recurring = tech_cells[keep], tech_recurring[keep]
    m = len(total)

    # Earnings bridge. Margins drawn uniformly between the last two reported
    # halves for each segment (a mechanical range, not a view).
    assumptions = {}
    s_rng = _last_two(frame, t, "services_margin_pct")
    p_rng = _last_two(frame, t, "products_margin_pct")
    assumptions["services_margin_pct_range"] = s_rng
    assumptions["products_margin_pct_range"] = p_rng
    gm_s = rng.uniform(*s_rng, m) / 100.0
    gm_p = rng.uniform(*p_rng, m) / 100.0
    cell_gm = float(cfg("forecast", "technology", "cell_gross_margin_pct", default=70.0)) / 100
    t_margins = frame.loc[frame["technology_rev"] < thr, "technology_margin_pct"].iloc[:t].dropna()
    rec_gm = float(t_margins.median()) / 100.0 if len(t_margins) else 0.4
    assumptions["technology_recurring_margin_pct"] = round(rec_gm * 100, 1)
    assumptions["technology_cell_margin_pct"] = round(cell_gm * 100, 1)
    gross = services * gm_s + products * gm_p + tech_recurring * rec_gm + tech_cells * cell_gm

    past = frame.iloc[:t].dropna(subset=["gross_profit", "ebitda", "pbt"])
    last2 = past.iloc[-2:]
    assoc_hist = last2["associate_profit"].fillna(0.0)
    opex_hist = last2["gross_profit"] - (last2["ebitda"] - assoc_hist)
    rev_ref = float(last2["group_rev"].mean())
    variable_share = rng.uniform(0.0, 1.0, m)
    opex = float(opex_hist.mean()) * (1 - variable_share + variable_share * total / rev_ref)
    assoc = rng.uniform(float(assoc_hist.min()), float(assoc_hist.max()), m)
    below = float((last2["ebitda"] - last2["pbt"]).mean())
    assumptions.update({
        "operating_cost_run_rate": round(float(opex_hist.mean())),
        "operating_cost_variable_share": "drawn 0..1 (0 = fixed at run-rate, 1 = scales with revenue)",
        "associate_profit_range": [round(float(assoc_hist.min())), round(float(assoc_hist.max()))],
        "depreciation_and_interest": round(below),
        "run_rates_from": last2["fiscal_half"].tolist(),
    })
    ebitda = gross - opex + assoc
    pbt = ebitda - below
    tax = float(cfg("forecast", "tax_rate", default=0.30))
    npat = (pbt - assoc) * (1 - tax) + assoc

    # Plain sensitivities for the brief: what moves profit, and by how much.
    gm_mix = float(np.median(gross / total))
    sensitivities = {
        "products_margin_5pts_pbt": round(float(np.median(products)) * 0.05),
        "revenue_1m_pbt": round(1e6 * (gm_mix - 0.5 * float(opex_hist.mean()) / rev_ref)),
    }
    same_half_last_year = frame.iloc[t - 2]
    pcp = {k: (None if pd.isna(same_half_last_year.get(k)) else float(same_half_last_year[k]))
           for k in ("group_rev", "services_rev", "products_rev", "technology_rev",
                     "ebitda", "pbt", "npat")}
    pcp["fiscal_half"] = same_half_last_year["fiscal_half"]

    return {
        "fiscal_half": label,
        "half_end": frame["half_end"].iloc[t].date().isoformat(),
        "sensitivities": sensitivities,
        "same_half_last_year": pcp,
        "services_method": s_how,
        "services_point": round(s_point), "products_point": round(p_point),
        "composite_z": None if pd.isna(comp.iloc[t]) else round(float(comp.iloc[t]), 2),
        "model_only": model_only,
        "guidance": conditioned,
        "forecast": {"services_rev": _q(services), "products_rev": _q(products),
                     "technology_rev": _q(technology), "group_rev": _q(total),
                     "gross_profit": _q(gross), "ebitda": _q(ebitda),
                     "pbt": _q(pbt), "npat": _q(npat)},
        "scheduled_technology": sched.to_dict("records"),
        "assumptions": assumptions,
        "draws_used": int(m),
    }


# --------------------------------------------------------------------------
# entry point
# --------------------------------------------------------------------------
def run(write: bool = True) -> dict:
    halves = history.build_halves()
    frame = with_future(halves, 2)
    obs = read_observations()
    leads = lead_table(frame, obs)
    comp, z = composite(leads)
    bt = backtest(frame, comp)

    n_hist = len(halves)
    first = simulate_half(frame, comp, bt, n_hist)
    second = simulate_half(
        frame, comp, bt, n_hist + 1,
        services_base=float(first["forecast"]["services_rev"]["p50"]),
        products_base=float(first["forecast"]["products_rev"]["p50"]))

    lead_specs = {s["name"]: s for s in cfg("forecast", "services_leads", default=[])}
    indicators = []
    for name in leads.columns:
        for t in (n_hist, n_hist + 1):
            indicators.append({
                "fiscal_half": frame["fiscal_half"].iloc[t], "name": name,
                "label": lead_specs[name].get("label", name),
                "value": None if pd.isna(leads[name].iloc[t]) else round(float(leads[name].iloc[t]), 1),
                "z": None if pd.isna(z[name].iloc[t]) else round(float(z[name].iloc[t]), 2)})

    hist_cols = ["fiscal_half", "basis", "services_rev", "products_rev",
                 "technology_rev", "group_rev", "gross_profit", "ebitda", "pbt",
                 "npat", "services_margin_pct", "products_margin_pct",
                 "technology_margin_pct", "associate_profit"]
    result = {
        "generated_at": pd.Timestamp.utcnow().strftime("%Y-%m-%d %H:%M UTC"),
        "history": json.loads(halves[hist_cols].to_json(orient="records")),
        "backtest": json.loads(bt.to_json(orient="records")),
        "metrics": metrics(bt),
        "forecasts": [first, second],
        "indicators": indicators,
        "guidance_record": guidance_record(halves),
        "caveats": [
            "Small sample: the track record is the halves shown, no more.",
            "Products is forecast as 'same as last half' because no external "
            "indicator improved on that out of sample.",
            "Earnings ranges come from mechanical margin and cost run-rates; "
            "edit data/manual/*.csv and config.yaml forecast.* to change them.",
        ],
    }
    if write:
        OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
        OUT_JSON.write_text(json.dumps(result, indent=1, default=str))
        record_snapshot(result)
    return result


SNAPSHOTS = REPO_ROOT / "docs" / "data" / "forecast_history.json"


def record_snapshot(result: dict) -> None:
    """Keep one line per day the medians change, so the brief can say what
    moved since the last one. Appends only; never rewrites earlier days."""
    today = result["generated_at"][:10]
    rows = json.loads(SNAPSHOTS.read_text()) if SNAPSHOTS.exists() else []
    for f in result["forecasts"]:
        snap = {"date": today, "fiscal_half": f["fiscal_half"],
                "guided": bool(f.get("guidance")),
                **{k: f["forecast"][k]["p50"] for k in ("group_rev", "pbt", "npat")}}
        prior = [r for r in rows if r["fiscal_half"] == f["fiscal_half"]]
        if prior and prior[-1]["date"] == today:
            rows[rows.index(prior[-1])] = snap
        elif not prior or any(abs(prior[-1][k] - snap[k]) > 20000
                              for k in ("group_rev", "pbt", "npat")):
            rows.append(snap)
    SNAPSHOTS.write_text(json.dumps(rows, indent=1))


def previous_snapshot(fiscal_half: str, before: str, min_days: int = 20) -> dict | None:
    """Latest stored forecast for `fiscal_half` at least `min_days` older than `before`."""
    if not SNAPSHOTS.exists():
        return None
    cutoff = pd.Timestamp(before) - pd.Timedelta(days=min_days)
    rows = [r for r in json.loads(SNAPSHOTS.read_text())
            if r["fiscal_half"] == fiscal_half and pd.Timestamp(r["date"]) <= cutoff]
    return rows[-1] if rows else None


def guidance_record(halves: pd.DataFrame) -> list[dict]:
    """Every guided range against what was then reported."""
    out = []
    actual = halves.set_index("fiscal_half")
    for _, g in load_guidance().iterrows():
        a = (actual.loc[g["fiscal_half"], g["metric"]]
             if g["fiscal_half"] in actual.index else np.nan)
        out.append({"issued": g["issued"], "fiscal_half": g["fiscal_half"],
                    "metric": g["metric"], "basis": g["basis"], "note": g["note"], "low": float(g["low"]), "high": float(g["high"]),
                    "actual": None if pd.isna(a) else float(a),
                    "outcome": (None if pd.isna(a) else
                                "below" if a < g["low"] else
                                "above" if a > g["high"] else "inside")})
    return out
