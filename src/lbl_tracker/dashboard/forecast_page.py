"""Forecast track-record page -> docs/forecast.html (+ PNG charts in docs/img).

Static PNGs (matplotlib) so the same charts drop into the email brief;
every chart has its numbers in a table underneath.
"""
from __future__ import annotations

import html
import json

from ..config import REPO_ROOT

INK, INK2, MUTED = "#0b0b0b", "#52514e", "#898781"
BLUE, ORANGE = "#2a78d6", "#b95328"       # validated pair (CVD dE 25.5)
BAND, HAIR, SURFACE = "#cfe1f7", "#e1e0d9", "#ffffff"


def _m(v):
    return None if v is None else v / 1e6


def _setup():
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    plt.rcParams.update({
        "font.family": "DejaVu Sans", "font.size": 10, "axes.edgecolor": HAIR,
        "axes.labelcolor": INK2, "xtick.color": INK2, "ytick.color": INK2,
        "axes.spines.top": False, "axes.spines.right": False,
        "axes.grid": True, "grid.color": HAIR, "grid.linewidth": 0.8,
        "axes.axisbelow": True, "figure.facecolor": SURFACE, "axes.facecolor": SURFACE,
    })
    return plt


def _line_chart(plt, path, title, subtitle, labels, actual, series, fan=None,
                guide=None, unit="A$m"):
    """series: list of (name, values, color, linestyle). fan: list of
    (label, p10, p50, p90). guide: list of (label, low, high, text)."""
    all_labels = labels + [f[0] for f in (fan or [])]
    x = {lab: i for i, lab in enumerate(all_labels)}
    fig, ax = plt.subplots(figsize=(9.6, 4.6), dpi=160)
    for name, vals, color, ls in series:
        pts = [(x[lab], v) for lab, v in zip(labels, vals) if v is not None]
        ax.plot([p[0] for p in pts], [p[1] for p in pts], color=color, lw=1.8,
                ls=ls, marker="o", ms=4.5, mfc=color, mec=SURFACE, mew=1.2,
                label=name, zorder=3)
    pts = [(x[lab], v) for lab, v in zip(labels, actual) if v is not None]
    ax.plot([p[0] for p in pts], [p[1] for p in pts], color=INK, lw=2.2,
            marker="o", ms=5.5, mfc=INK, mec=SURFACE, mew=1.4, label="Actual", zorder=4)
    if fan:
        for lab, p10, p50, p90 in fan:
            xi = x[lab]
            ax.fill_between([xi - 0.28, xi + 0.28], [p10, p10], [p90, p90],
                            color=BAND, zorder=2, lw=0)
            ax.plot([xi - 0.28, xi + 0.28], [p50, p50], color=BLUE, lw=2.4, zorder=3)
            span = ax.get_ylim()[1] - ax.get_ylim()[0]
            if (p90 - p10) < 0.09 * span:      # narrow band: one label, no collisions
                ax.annotate(f"{p50:.1f}  ({p10:.1f}-{p90:.1f})", (xi, p10),
                            xytext=(0, -11), textcoords="offset points",
                            ha="center", va="center", fontsize=8.6, color=INK)
            else:
                ax.annotate(f"{p50:.1f}", (xi + 0.33, p50), va="center", fontsize=9,
                            color=INK)
                ax.annotate(f"{p90:.1f}", (xi + 0.33, p90), va="center", fontsize=8,
                            color=MUTED)
                ax.annotate(f"{p10:.1f}", (xi + 0.33, p10), va="center", fontsize=8,
                            color=MUTED)
        ax.axvline(len(labels) - 0.5, color=MUTED, lw=0.9, ls=(0, (2, 3)))
        ax.plot([], [], color=BLUE, lw=6, alpha=0.35, label="Forecast range P10-P90 (line = median)")
    if guide:
        for lab, lo, hi, _txt in guide:
            xi = x[lab]
            ax.plot([xi - 0.36, xi - 0.36], [lo, hi], color=INK2, lw=3.2,
                    solid_capstyle="butt", zorder=5)
        ax.plot([], [], color=INK2, lw=3.2, label="Company guidance / statement")
    ax.set_xticks(range(len(all_labels)))
    ax.set_xticklabels(all_labels, rotation=0, fontsize=8.5)
    ax.set_xlim(-0.6, len(all_labels) + (0.75 if fan else -0.4))
    ax.set_ylabel(unit)
    ax.set_title(title, loc="left", fontsize=12.5, color=INK, fontweight="bold", pad=24)
    ax.text(0, 1.035, subtitle, transform=ax.transAxes, fontsize=9.3, color=INK2)
    ax.legend(loc="upper left", frameon=False, fontsize=8.8, ncol=2)
    lo_y, hi_y = ax.get_ylim()
    ax.set_ylim(min(0, lo_y), hi_y * 1.12)
    fig.tight_layout()
    fig.savefig(path, facecolor=SURFACE)
    plt.close(fig)


def _error_chart(plt, path, metrics):
    """One small panel per measure (each has its own unit - never one axis)."""
    panels = []
    if "services" in metrics:
        m = metrics["services"]
        panels.append((f"Services revenue\n(% miss, {m['n']} halves)",
                       [("Model", m["model"], BLUE),
                        ("Same as last half", m["naive_last"], ORANGE)]))
    if "group_revenue" in metrics:
        m = metrics["group_revenue"]
        panels.append((f"Group revenue\n(% miss, {m['n']} halves)",
                       [("Model", m["model"], BLUE),
                        ("Same as last half", m["naive_last"], ORANGE),
                        ("Same half last year", m["naive_yoy"], MUTED)]))
    if "pbt" in metrics:
        m = metrics["pbt"]
        panels.append((f"Profit before tax\n(A$m miss, {m['n']} halves)",
                       [("Model", m["model"], BLUE),
                        ("Same as last half", m["naive_last"], ORANGE),
                        ("Same half last year", m["naive_yoy"], MUTED)]))
    fig, axes = plt.subplots(1, len(panels), figsize=(9.6, 3.3), dpi=160)
    for ax, (title, bars) in zip(axes, panels):
        for i, (name, val, color) in enumerate(bars):
            y = len(bars) - 1 - i
            ax.barh(y, val, height=0.62, color=color)
            ax.text(val * 1.03, y, f"{val:g}", va="center", fontsize=9.5, color=INK)
        ax.set_yticks(range(len(bars)))
        ax.set_yticklabels([b[0] for b in bars][::-1], fontsize=9, color=INK)
        ax.set_xlim(0, max(b[1] for b in bars) * 1.22)
        ax.grid(axis="y", visible=False)
        ax.set_title(title, loc="left", fontsize=10, color=INK2)
    fig.suptitle("Average out-of-sample miss by method (shorter is better)",
                 x=0.012, ha="left", fontsize=12.5, color=INK, fontweight="bold")
    fig.tight_layout(rect=(0, 0, 1, 0.93))
    fig.savefig(path, facecolor=SURFACE)
    plt.close(fig)


def _fmt(v, nd=2):
    return "–" if v is None else f"{v / 1e6:,.{nd}f}"


def _table(headers, rows):
    head = "".join(f"<th>{html.escape(h)}</th>" for h in headers)
    body = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows)
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def build() -> str:
    path = REPO_ROOT / "docs" / "data" / "forecast.json"
    if not path.exists():
        raise RuntimeError("run `lbl-tracker forecast` first")
    d = json.loads(path.read_text())
    plt = _setup()
    img = REPO_ROOT / "docs" / "img"
    img.mkdir(parents=True, exist_ok=True)

    bt = d["backtest"]
    labels = [r["fiscal_half"] for r in bt]
    fc = d["forecasts"]
    guides = {}
    for g in d["guidance_record"]:
        guides.setdefault(g["metric"], []).append(
            (g["fiscal_half"], g["low"] / 1e6, g["high"] / 1e6, g.get("note", "")))

    def fan(key):
        return [(f["fiscal_half"], *(f["forecast"][key][q] / 1e6 for q in ("p10", "p50", "p90")))
                for f in fc]

    def gfor(metric):
        known = set(labels) | {f["fiscal_half"] for f in fc}
        out = []
        for lab, lo, hi, txt in guides.get(metric, []):
            if lab in known:
                if hi - lo < 0.05:        # a single-value statement: draw a short tick
                    lo, hi = lo - 0.15, hi + 0.15
                out.append((lab, lo, hi, txt))
        return out

    m = d["metrics"]
    gr = m.get("group_revenue", {})
    _line_chart(
        plt, img / "forecast_group_revenue.png",
        "Group revenue: forecast made at the start of each half vs what was reported",
        f"Average miss {gr.get('model')}% for the model vs {gr.get('naive_last')}% for "
        f"'same as last half' over {gr.get('n')} halves - no edge at group level",
        labels, [_m(r["group_actual"]) for r in bt],
        [("Model (made 6 months ahead)", [_m(r["group_model"]) for r in bt], BLUE, "-"),
         ("Naive: same as last half", [_m(r["group_naive_last"]) for r in bt], ORANGE, (0, (4, 2)))],
        fan=fan("group_rev"), guide=gfor("group_rev"))
    sv = m.get("services", {})
    _line_chart(
        plt, img / "forecast_services.png",
        "Services revenue: the leading-indicator model has been modestly better than naive",
        f"Average miss {sv.get('model')}% vs {sv.get('naive_last')}% for 'same as last half' "
        f"({sv.get('n')} halves, {sv.get('first')}-{sv.get('last')})",
        labels, [_m(r["services_actual"]) for r in bt],
        [("Model (made 6 months ahead)",
          [_m(r["services_model"]) if r["services_method"] == "indicator model" else None for r in bt],
          BLUE, "-"),
         ("Naive: same as last half", [_m(r["services_naive_last"]) for r in bt], ORANGE, (0, (4, 2)))],
        fan=fan("services_rev"))
    pr = m.get("products", {})
    _line_chart(
        plt, img / "forecast_products.png",
        "Products revenue: nothing external beats 'same as last half'",
        f"Average miss {pr.get('model')}% over {pr.get('n')} halves; two OEM customers' "
        "ordering decisions drive the swings",
        labels, [_m(r["products_actual"]) for r in bt],
        [("Model = last reported half", [_m(r["products_model"]) for r in bt], BLUE, "-")],
        fan=fan("products_rev"))
    pb = m.get("pbt", {})
    _line_chart(
        plt, img / "forecast_pbt.png",
        "Profit before tax: forecast made at the start of each half vs reported",
        f"Average miss A${pb.get('model')}m for the model vs A${pb.get('naive_yoy')}m for "
        f"'same half last year' and A${pb.get('naive_last')}m for 'same as last half'",
        labels, [_m(r["pbt_actual"]) for r in bt],
        [("Model (made 6 months ahead)", [_m(r["pbt_model"]) for r in bt], BLUE, "-"),
         ("Naive: same half last year", [_m(r["pbt_naive_yoy"]) for r in bt], ORANGE, (0, (4, 2)))],
        fan=fan("pbt"), guide=gfor("pbt"))
    _error_chart(plt, img / "forecast_errors.png", m)

    # ---- tables ----------------------------------------------------------
    fc_rows = []
    names = [("group_rev", "Group revenue"), ("services_rev", "Services"),
             ("products_rev", "Products"), ("technology_rev", "Technology"),
             ("gross_profit", "Gross profit"), ("ebitda", "EBITDA (incl. Gateway share)"),
             ("pbt", "Profit before tax"), ("npat", "NPAT")]
    for f in fc:
        for key, name in names:
            q = f["forecast"][key]
            fc_rows.append([f["fiscal_half"], name, _fmt(q["p10"]),
                            f"<b>{_fmt(q['p50'])}</b>", _fmt(q["p90"])])
    bt_rows = [[r["fiscal_half"], _fmt(r["group_actual"]), _fmt(r["group_model"]),
                _fmt(r["group_naive_last"]), _fmt(r["services_actual"]),
                _fmt(r["services_model"]), _fmt(r["products_actual"]),
                _fmt(r["products_model"]), _fmt(r["pbt_actual"]), _fmt(r["pbt_model"]),
                _fmt(r["pbt_naive_yoy"])] for r in bt]
    ind_rows = [[i["fiscal_half"], html.escape(i["label"]),
                 "–" if i["value"] is None else f"{i['value']:+.1f}",
                 "–" if i["z"] is None else f"{i['z']:+.2f}"] for i in d["indicators"]]
    g_rows = [[g["issued"], g["fiscal_half"], g["metric"], g.get("basis", ""),
               f"{_fmt(g['low'])}–{_fmt(g['high'])}", _fmt(g["actual"]),
               g["outcome"] or "pending"] for g in d["guidance_record"]]
    notes = []
    for f in fc:
        a = f["assumptions"]
        g = f.get("guidance")
        gtxt = (f"Conditioned on guidance of A${g['low'] / 1e6:.1f}m–{g['high'] / 1e6:.1f}m "
                f"(issued {g['issued']}); the model on its own was "
                f"{g['model_only_median_vs_guidance_mid_pct']:+.1f}% versus the guided midpoint."
                if g else "No guided range for this half - model only.")
        notes.append(
            f"<li><b>{f['fiscal_half']}</b>: {gtxt} Services margin "
            f"{a['services_margin_pct_range'][0]}–{a['services_margin_pct_range'][1]}%, "
            f"Products margin {a['products_margin_pct_range'][0]}–"
            f"{a['products_margin_pct_range'][1]}% (the last two reported halves), "
            f"operating costs A${a['operating_cost_run_rate'] / 1e6:.2f}m run-rate, "
            f"depreciation and interest A${a['depreciation_and_interest'] / 1e6:.2f}m.</li>")

    page = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>LBL earnings forecast and track record</title>
<style>
body{{font:15px/1.5 -apple-system,Segoe UI,Helvetica,Arial,sans-serif;color:{INK};
background:#fcfcfb;margin:0}}main{{max-width:1040px;margin:0 auto;padding:28px 20px 60px}}
h1{{font-size:24px;margin:0 0 4px}}h2{{font-size:18px;margin:34px 0 8px}}
p,li{{color:{INK2}}}img{{width:100%;height:auto;border:1px solid {HAIR};border-radius:6px;
background:#fff;margin:10px 0}}table{{border-collapse:collapse;width:100%;font-size:13px;
margin:8px 0 18px}}th,td{{border-bottom:1px solid {HAIR};padding:5px 8px;text-align:right}}
th:first-child,td:first-child,th:nth-child(2),td:nth-child(2){{text-align:left}}
th{{color:{MUTED};font-weight:600}}.small{{font-size:12.5px;color:{MUTED}}}
a{{color:{BLUE}}}details{{margin:6px 0 18px}}
</style></head><body><main>
<p class="small"><a href="index.html">&larr; indicator dashboard</a> &middot; generated {d['generated_at']}</p>
<h1>LaserBond earnings forecast</h1>
<p>Ranges for the next two halves, and how the same method would have done on every
half since {labels[0]} using only information available before each half began.
All figures A$m.</p>
<h2>Next two halves</h2>
{_table(["Half", "Line", "P10", "Median", "P90"], fc_rows)}
<ul>{''.join(notes)}</ul>
<h2>Track record</h2>
<img src="img/forecast_group_revenue.png" alt="Group revenue: actual, model and naive forecasts by half, with forecast ranges">
<img src="img/forecast_services.png" alt="Services revenue: actual, model and naive forecasts by half">
<img src="img/forecast_products.png" alt="Products revenue: actual and last-half forecast by half">
<img src="img/forecast_pbt.png" alt="Profit before tax: actual, model and naive forecasts by half">
<img src="img/forecast_errors.png" alt="Average out-of-sample miss by method">
<details open><summary>Backtest numbers</summary>
{_table(["Half", "Group actual", "Group model", "Group naive", "Services actual",
         "Services model", "Products actual", "Products model", "PBT actual",
         "PBT model", "PBT same half last yr"], bt_rows)}</details>
<h2>Services leading indicators</h2>
<p class="small">Each is a six-month average ending at the start of the half shown
(year-on-year % change, or the growth rate itself), and its z-score against its own
earlier readings.</p>
{_table(["For half", "Indicator", "Reading", "z-score"], ind_rows)}
<h2>Company guidance against outcomes</h2>
{_table(["Issued", "Half", "Metric", "Type", "Guided (A$m)", "Actual", "Outcome"], g_rows)}
<h2>What to keep in mind</h2>
<ul>{''.join(f'<li>{html.escape(c)}</li>' for c in d['caveats'])}</ul>
</main></body></html>"""
    out = REPO_ROOT / "docs" / "forecast.html"
    out.write_text(page)
    return str(out)
