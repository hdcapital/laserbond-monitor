"""LaserBond's own reported history, by fiscal half.

Source of truth: data/manual/lbl_filings.csv - a long table of figures
read from LBL's Appendix 4D / annual-report segment notes, one row per
(period, metric) with the filing URL. `lbl-tracker verify-filings`
re-downloads every filing and checks each exact figure is literally
present in its text.

LBL reports first halves (Appendix 4D) and full years (annual report).
Second halves are DERIVED here as FY minus 1H - arithmetic on two
reported figures, flagged `basis = derived` - and are never estimated.
A half is only emitted for a metric when both inputs exist.

Fiscal year ends 30 June: "1H24" = Jul-Dec 2023, "2H24" = Jan-Jun 2024.
The legacy calendar label used by backtest.py is kept in `half`
("2023H2" = 1H24, "2024H1" = 2H24).
"""
from __future__ import annotations

import logging

import pandas as pd

from ..config import REPO_ROOT

log = logging.getLogger("lbl_tracker.history")

FILINGS_CSV = REPO_ROOT / "data" / "manual" / "lbl_filings.csv"
HISTORY_CSV = REPO_ROOT / "data" / "manual" / "lbl_segment_history.csv"

FLOWS = ["services_rev", "products_rev", "technology_rev", "group_rev",
         "gross_profit", "ebitda", "pbt", "npat", "services_ebitda",
         "products_ebitda", "technology_ebitda", "associate_profit"]
MARGINS = {"services_margin_pct": "services_rev",
           "products_margin_pct": "products_rev",
           "technology_margin_pct": "technology_rev"}
SEGMENT_REVS = ["services_rev", "products_rev", "technology_rev"]


def load_filings() -> pd.DataFrame:
    df = pd.read_csv(FILINGS_CSV)
    df["value"] = pd.to_numeric(df["value"], errors="coerce")
    return df


def _wide(df: pd.DataFrame) -> pd.DataFrame:
    # Later rows win, so a restated comparative appended after the original
    # replaces it; exact beats rounded when both exist for the same cell.
    df = df.assign(_rank=(df["precision"] == "exact").astype(int),
                   _order=range(len(df)))
    df = df.sort_values(["_rank", "_order"]).drop_duplicates(
        ["period", "metric"], keep="last")
    return df.pivot(index="period", columns="metric", values="value")


def fiscal_half_end(fy: int, half: int) -> pd.Timestamp:
    return (pd.Timestamp(year=fy - 1, month=12, day=31) if half == 1
            else pd.Timestamp(year=fy, month=6, day=30))


def build_halves() -> pd.DataFrame:
    """One row per fiscal half with reported/derived figures (A$)."""
    wide = _wide(load_filings())
    years = sorted({int(p[2:]) for p in wide.index if p.startswith("FY")}
                   | {int(p[2:]) for p in wide.index if p.startswith("1H")})
    rows = []
    for yy in years:
        fy = 2000 + yy
        h1 = wide.loc[f"1H{yy:02d}"] if f"1H{yy:02d}" in wide.index else None
        full = wide.loc[f"FY{yy:02d}"] if f"FY{yy:02d}" in wide.index else None
        if h1 is not None:
            row = {"fiscal_half": f"1H{yy:02d}", "half": f"{fy - 1}H2",
                   "half_end": fiscal_half_end(fy, 1), "basis": "reported"}
            for col in FLOWS + list(MARGINS):
                row[col] = h1.get(col)
            rows.append(row)
        if h1 is not None and full is not None:
            row = {"fiscal_half": f"2H{yy:02d}", "half": f"{fy}H1",
                   "half_end": fiscal_half_end(fy, 2), "basis": "derived"}
            for col in FLOWS:
                a, b = full.get(col), h1.get(col)
                if col == "associate_profit" and pd.notna(a) and pd.isna(b):
                    b = 0.0  # associate acquired mid-year: no 1H share
                row[col] = (a - b) if pd.notna(a) and pd.notna(b) else None
            for mcol, rcol in MARGINS.items():
                # 2H margin from FY and 1H gross-profit dollars implied by the
                # disclosed percentages (one-decimal rounding carries through).
                fy_m, h1_m = full.get(mcol), h1.get(mcol)
                fy_r, h1_r = full.get(rcol), h1.get(rcol)
                if all(pd.notna(x) for x in (fy_m, h1_m, fy_r, h1_r)) and fy_r > h1_r:
                    row[mcol] = round((fy_m * fy_r - h1_m * h1_r) / (fy_r - h1_r), 1)
                else:
                    row[mcol] = None
            rows.append(row)
    out = pd.DataFrame(rows).sort_values("half_end").reset_index(drop=True)
    for col in FLOWS + list(MARGINS):
        out[col] = pd.to_numeric(out[col], errors="coerce")
    return out


def build_annual() -> pd.DataFrame:
    wide = _wide(load_filings())
    fy = wide[wide.index.str.startswith("FY")].copy()
    fy.insert(0, "fy", [2000 + int(p[2:]) for p in fy.index])
    return fy.sort_values("fy").reset_index(drop=True)


def integrity_report(halves: pd.DataFrame | None = None) -> list[str]:
    """Arithmetic cross-checks; an empty list means all pass."""
    halves = build_halves() if halves is None else halves
    problems = []
    for _, r in halves.iterrows():
        seg = [r[c] for c in SEGMENT_REVS]
        if all(pd.notna(x) for x in seg) and pd.notna(r["group_rev"]):
            # $5 for exact inputs; FY18 segments are only disclosed to $1k.
            if abs(sum(seg) - r["group_rev"]) > max(5.0, 2e-4 * r["group_rev"]):
                problems.append(f"{r['fiscal_half']}: segments sum {sum(seg):,.0f} "
                                f"!= group {r['group_rev']:,.0f}")
        for c in SEGMENT_REVS + ["group_rev"]:
            if pd.notna(r[c]) and r[c] < 0:
                problems.append(f"{r['fiscal_half']}: negative {c}")
    return problems


def write_history() -> dict:
    halves = build_halves()
    problems = integrity_report(halves)
    if problems:
        raise ValueError("lbl_filings.csv fails cross-checks: " + "; ".join(problems))
    out = halves.copy()
    out["half_end"] = out["half_end"].dt.date.astype(str)
    cols = ["half", "services_rev", "products_rev", "technology_rev",
            "services_margin_pct", "products_margin_pct", "technology_margin_pct",
            "fiscal_half", "half_end", "basis", "group_rev", "gross_profit",
            "ebitda", "pbt", "npat", "services_ebitda", "products_ebitda",
            "technology_ebitda", "associate_profit"]
    out[cols].to_csv(HISTORY_CSV, index=False, float_format="%.1f")
    return {"halves": int(len(out)), "first": out["fiscal_half"].iloc[0],
            "last": out["fiscal_half"].iloc[-1], "path": str(HISTORY_CSV)}


def verify_filings() -> dict:
    """Re-download every cited filing and confirm each exact figure appears
    in its text (grounding check; needs network)."""
    import io
    import re

    from pypdf import PdfReader

    from ..http import get_impersonated

    df = load_filings()
    report = {"checked": 0, "missing": [], "unreachable": []}
    for url, grp in df.groupby("source_url"):
        try:
            resp = get_impersonated(url)
            if resp.content[:4] == b"%PDF":
                text = " ".join((p.extract_text() or "")
                                for p in PdfReader(io.BytesIO(resp.content)).pages)
            else:
                text = resp.text
        except Exception as exc:  # noqa: BLE001
            report["unreachable"].append({"url": url, "error": str(exc)[:120]})
            continue
        flat = re.sub(r"\s+", "", text)
        for _, r in grp[grp["precision"] == "exact"].iterrows():
            v = float(r["value"])
            if r["metric"].endswith("_pct"):
                needle = f"{v:.1f}%"
            elif int(v) == 0:
                continue
            else:
                needle = f"{abs(int(v)):,}"
            report["checked"] += 1
            if needle not in flat:
                report["missing"].append({"period": r["period"], "metric": r["metric"],
                                          "value": r["value"], "url": url})
    return report
