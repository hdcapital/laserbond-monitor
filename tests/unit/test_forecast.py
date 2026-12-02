"""Forecast model, history derivation, technology dedupe, grounding.
Synthetic inputs only, except the cross-checks on the committed filings table."""
import numpy as np
import pandas as pd
import pytest

from lbl_tracker.analytics import forecast as fc
from lbl_tracker.analytics import history
from lbl_tracker.analytics import pulses
from lbl_tracker.ingest import lbl_disclosures as disc


@pytest.fixture(autouse=True)
def real_config():
    """These tests read the repo's own config.yaml; drop any cached
    synthetic config left by another test module."""
    import lbl_tracker.config as config
    config.load_config.cache_clear()
    yield
    config.load_config.cache_clear()


def test_fiscal_half_labels_and_dates():
    assert fc.next_fiscal_half("1H27") == "2H27"
    assert fc.next_fiscal_half("2H27") == "1H28"
    assert fc.half_end("1H27") == pd.Timestamp("2026-12-31")
    assert fc.half_end("2H27") == pd.Timestamp("2027-06-30")


def test_second_half_is_full_year_minus_first_half():
    h = history.build_halves().set_index("fiscal_half")
    f = history.load_filings()
    fy = f[(f.period == "FY26") & (f.metric == "services_rev")]["value"].iloc[-1]
    h1 = f[(f.period == "1H26") & (f.metric == "services_rev")]["value"].iloc[-1]
    assert h.loc["2H26", "services_rev"] == pytest.approx(fy - h1)
    assert h.loc["2H26", "basis"] == "derived"
    assert h.loc["1H26", "basis"] == "reported"


def test_lead_feature_uses_only_the_window_before_the_lead():
    idx = pd.period_range("2020-01", "2024-12", freq="M")
    s = pd.Series(100.0, index=idx)
    s[idx >= pd.Period("2024-07")] = 1e6      # data the forecast must not see
    # half ending Dec 2024, 7-month lead -> window ends May 2024
    assert fc.lead_feature(s, pd.Timestamp("2024-12-31"), 7, "yoy") == pytest.approx(0.0)
    assert np.isnan(fc.lead_feature(pd.Series(dtype=float), pd.Timestamp("2024-12-31"), 7, "yoy"))
    thin = s[idx >= pd.Period("2024-05")]     # no year-earlier window
    assert np.isnan(fc.lead_feature(thin, pd.Timestamp("2024-12-31"), 7, "yoy"))


def test_composite_z_never_uses_later_readings():
    leads = pd.DataFrame({"a": [1.0, 2, 3, 4, 5, 6, 7, 100.0]})
    comp, _ = fc.composite(leads, min_hist=5)
    early = comp.iloc[5]
    leads2 = leads.copy()
    leads2.loc[7, "a"] = -100.0               # change the future
    comp2, _ = fc.composite(leads2, min_hist=5)
    assert comp2.iloc[5] == pytest.approx(early)
    assert comp.iloc[:5].isna().all()


def test_ridge_slope_shrinks_toward_mean():
    x = np.array([-1.0, 0.0, 1.0, 2.0]); y = 2 * x
    assert fc.ridge_slope(x, y, 0.0)(3.0) == pytest.approx(6.0)
    assert abs(fc.ridge_slope(x, y, 1e9)(3.0) - y.mean()) < 1e-6


def test_backtest_rows_use_prior_half_only():
    halves = history.build_halves()
    frame = fc.with_future(halves, 2)
    comp = pd.Series(np.nan, index=frame.index)      # indicators unavailable
    bt = fc.backtest(frame, comp).set_index("fiscal_half")
    h = halves.set_index("fiscal_half")
    assert bt.loc["2H26", "products_model"] == h.loc["1H26", "products_rev"]
    assert bt.loc["2H26", "services_model"] == h.loc["1H26", "services_rev"]
    assert "1H27" not in bt.index                     # unreported halves excluded


def test_technology_counts_deals_not_mentions():
    ev = pd.DataFrame([
        {"date": "2026-08-19", "stage": "agreement", "counterparty": "Komatsu",
         "value_aud": 2400000, "recognised_aud": None, "description": "first licensing agreement valued at $2.4 million"},
        {"date": "2026-10-14", "stage": "agreement", "counterparty": "Komatsu",
         "value_aud": 2400000, "recognised_aud": None, "description": "executed its first licensing agreement in August 2025"},
        {"date": "2026-10-21", "stage": "commissioned", "counterparty": "Komatsu",
         "value_aud": 2400000, "recognised_aud": None, "description": "the first cell is now in operation"},
        {"date": "2026-10-14", "stage": "agreement", "counterparty": "Komatsu",
         "value_aud": None, "recognised_aud": None, "description": "secured a second licensing agreement"},
        {"date": "2026-10-14", "stage": "cell_ordered", "counterparty": "Komatsu",
         "value_aud": None, "recognised_aud": None, "description": "provides for a second modular laser cladding cell"},
        {"date": "2026-10-21", "stage": "agreement", "counterparty": "Metal 7 Inc",
         "value_aud": None, "recognised_aud": None, "description": "Collaboration Agreement"},
    ])
    deals = pulses.technology_deals(ev).set_index("deal")
    assert set(deals.index) == {"komatsu-1", "komatsu-2", "metal-7-1"}
    assert deals.loc["komatsu-1", "stage"] == "commissioned"
    assert deals.loc["komatsu-2", "stage"] == "cell_ordered"
    assert deals["value_aud"].sum() == 2400000        # one contract, counted once


@pytest.mark.parametrize("value,ok", [
    (19000000, True), (20000000, True), (9000000, False), (4800000, True),
    (58.3, True), (8.3, False), (23008876, True), (23000000, False), (None, True),
])
def test_disclosure_numbers_must_be_in_the_document(value, ok):
    text = ("1H FY27 revenue is expected to be in the range of $19.0 million to "
            "$20.0m. Cash was $4.8m. Margin 58.3%. Revenue $23,008,876")
    assert disc.number_in_text(value, text) is ok


def test_ungrounded_disclosure_figures_are_dropped():
    result = {"guidance": [{"fiscal_half_or_year": "1H FY27", "low_aud": 19000000,
                            "high_aud": 21000000}],
              "reported": [{"period": "FY26", "segment": "group", "metric": "cash",
                            "value": 4800000},
                           {"period": "FY26", "segment": "group", "metric": "npat",
                            "value": 5100000}]}
    cleaned, dropped = disc.ground(result, "revenue of $19.0m; cash $4.8m")
    assert cleaned["guidance"][0]["low_aud"] == 19000000
    assert cleaned["guidance"][0]["high_aud"] is None
    assert len(cleaned["reported"]) == 1 and len(dropped) == 2


def test_census_parser_takes_the_total_row_only():
    from lbl_tracker.ingest import census_trade as ct
    payload = [["CTY_CODE", "CTY_NAME", "GEN_VAL_MO", "GEN_QY1_MO", "UNIT_QY1", "time"],
               ["-", "TOTAL FOR ALL COUNTRIES", "3000", "30", "KG", "2026-01"],
               ["5700", "CHINA", "2000", "20", "KG", "2026-01"],
               ["0003", "EUROPEAN UNION", "1000", "10", "KG", "2026-01"]]
    out = ct.parse(payload, None)
    assert out["value"].tolist() == [3000] and out["quantity"].tolist() == [30]
    assert ct.parse(payload, "5700")["value"].tolist() == [2000]
    with pytest.raises(ct.CensusError):
        ct.parse(payload[:1] + payload[2:], None)      # no total row: never sum
    with pytest.raises(ct.CensusError):
        ct.parse({"error": "x"}, None)


def test_brief_helpers_speak_plainly():
    from lbl_tracker import email_brief as eb
    assert eb._result_month("1H27") == "late Feb 2027"
    assert eb._result_month("2H27") == "late Aug 2027"
    assert eb._half_words("1H27") == "six months to Dec 2026"
    assert eb._fy("2H27") == "2H FY27"
    assert eb._pct_change(19.5, 23.0) == pytest.approx(-15.2, abs=0.1)
    assert eb._pct_change(1.0, None) is None and eb._pct_change(1.0, 0) is None
    assert eb._m(1270930) == "1.3" and eb._m(None) == "—"


def test_forecast_snapshot_lookup_needs_an_older_entry(tmp_path, monkeypatch):
    import json
    snaps = tmp_path / "h.json"
    snaps.write_text(json.dumps([
        {"date": "2026-11-01", "fiscal_half": "1H27", "group_rev": 23e6, "pbt": 3e6, "npat": 2e6},
        {"date": "2026-12-01", "fiscal_half": "1H27", "group_rev": 19.5e6, "pbt": 1.3e6, "npat": 1e6}]))
    monkeypatch.setattr(fc, "SNAPSHOTS", snaps)
    assert fc.previous_snapshot("1H27", "2026-12-03")["date"] == "2026-11-01"
    assert fc.previous_snapshot("1H27", "2026-11-05") is None
    assert fc.previous_snapshot("2H27", "2026-12-03") is None
