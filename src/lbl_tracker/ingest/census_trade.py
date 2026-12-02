"""US Census Bureau International Trade API (free key): monthly US imports.

Why: LaserBond's largest input cost is tungsten carbide powder and no free
spot price exists. US general-import value / quantity for the tungsten
carbide and tungsten powder tariff lines is an actual transacted price,
monthly, back to 2013. A third series - US imports of pump parts from
Australia - is stored as context on LBL's export channel to its OEMs.

Needs CENSUS_API_KEY (the API answers a missing key with an HTML page);
without it the module is dormant and writes nothing.

Series (config.yaml -> census.series), date = month end:
  census.<name>.value_usd        general imports value, US$
  census.<name>.quantity         first unit of quantity (kg for the tungsten lines)
  census.<name>.unit_value_usd   value / quantity - only when quantity > 0
"""
from __future__ import annotations

import logging
import os

import pandas as pd

from ..config import cfg
from ..http import get
from ..store import log_gap, now_utc, write_observations

log = logging.getLogger("lbl_tracker.census_trade")

SOURCE = "census_trade"
API = "https://api.census.gov/data/timeseries/intltrade/imports/hs"
TOTAL_NAME = "TOTAL FOR ALL COUNTRIES"

DEFAULT_SERIES = {
    "tungsten_carbide": {"commodity": "2849903000", "level": "HS10"},
    "tungsten_powder": {"commodity": "8101100000", "level": "HS10"},
    "pump_parts_from_australia": {"commodity": "841391", "level": "HS6",
                                  "country": "6021"},
}


class CensusError(RuntimeError):
    pass


def parse(payload, want_country: str | None) -> pd.DataFrame:
    """Census returns a JSON array: header row then data rows (all strings).
    Returns one row per month: time, value, quantity."""
    if not isinstance(payload, list) or len(payload) < 2:
        raise CensusError(f"unexpected Census payload shape: {str(payload)[:200]}")
    df = pd.DataFrame(payload[1:], columns=payload[0])
    need = {"GEN_VAL_MO", "GEN_QY1_MO", "CTY_CODE", "CTY_NAME", "time"}
    if not need.issubset(df.columns):
        raise CensusError(f"Census columns changed: {list(df.columns)}")
    df = df.loc[:, ~df.columns.duplicated()]
    if want_country:
        sel = df[df["CTY_CODE"] == want_country]
    else:
        sel = df[df["CTY_NAME"].str.upper() == TOTAL_NAME]
        if sel.empty:
            raise CensusError("no 'TOTAL FOR ALL COUNTRIES' row in the Census "
                              "response - refusing to sum country rows (regional "
                              f"aggregates would double count). Names seen: "
                              f"{sorted(df['CTY_NAME'].unique())[:8]}")
    if sel.empty:
        raise CensusError(f"no rows for country {want_country}")
    out = pd.DataFrame({
        "time": sel["time"],
        "value": pd.to_numeric(sel["GEN_VAL_MO"], errors="coerce"),
        "quantity": pd.to_numeric(sel["GEN_QY1_MO"], errors="coerce"),
    })
    if out["time"].duplicated().any():
        raise CensusError("more than one row per month after filtering")
    return out.sort_values("time").reset_index(drop=True)


def fetch_one(name: str, spec: dict, key: str) -> pd.DataFrame:
    params = {"get": "CTY_CODE,CTY_NAME,GEN_VAL_MO,GEN_QY1_MO,UNIT_QY1",
              "COMM_LVL": spec.get("level", "HS10"),
              "I_COMMODITY": spec["commodity"],
              "time": "from 2013-01", "key": key}
    if spec.get("country"):
        params["CTY_CODE"] = spec["country"]
    resp = get(API, params=params)
    if "json" not in resp.headers.get("Content-Type", "") and resp.text.lstrip().startswith("<"):
        raise CensusError("Census returned HTML, not data - key missing, not yet "
                          "activated (click the link in the Census email) or invalid")
    monthly = parse(resp.json(), spec.get("country"))
    url = f"{API}?COMM_LVL={params['COMM_LVL']}&I_COMMODITY={spec['commodity']}"
    if spec.get("country"):
        url += f"&CTY_CODE={spec['country']}"
    dates = pd.to_datetime(monthly["time"], format="%Y-%m") + pd.offsets.MonthEnd(0)
    retrieved = now_utc()
    frames = [
        pd.DataFrame({"series_id": f"census.{name}.value_usd", "date": dates,
                      "value": monthly["value"].values}),
        pd.DataFrame({"series_id": f"census.{name}.quantity", "date": dates,
                      "value": monthly["quantity"].values}),
    ]
    ok = monthly["quantity"] > 0
    frames.append(pd.DataFrame({
        "series_id": f"census.{name}.unit_value_usd", "date": dates[ok.values],
        "value": (monthly["value"][ok] / monthly["quantity"][ok]).values}))
    out = pd.concat(frames, ignore_index=True)
    out["source_url"] = url          # never store the key
    out["retrieved_at"] = retrieved
    return out


def fetch() -> pd.DataFrame:
    key = os.environ.get("CENSUS_API_KEY", "").strip()
    if not key:
        raise CensusError("CENSUS_API_KEY not set")
    series = cfg("census", "series", default=DEFAULT_SERIES)
    frames, errors = [], []
    for name, spec in series.items():
        try:
            frames.append(fetch_one(name, spec, key))
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{name}: {str(exc).replace(key, '***')}")
    fetch.errors = errors
    if not frames:
        raise CensusError(f"every Census series failed: {errors}")
    return pd.concat(frames, ignore_index=True)


def ingest() -> dict:
    if not os.environ.get("CENSUS_API_KEY", "").strip():
        log.info("census_trade: no CENSUS_API_KEY - module dormant, nothing written")
        return {"rows_written": 0, "dormant": True}
    stats = write_observations(SOURCE, fetch())
    if fetch.errors:
        for e in fetch.errors:
            log_gap(SOURCE, "*", e)
        raise CensusError(f"some Census series failed (others stored): {fetch.errors}")
    return stats
