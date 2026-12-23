"""Tests for what-to-run-next, run quality and the performance link (run: python -m pytest -q)."""
import numpy as np
import pandas as pd

import phase_next as nxt
import phase_perf as perf
import phase_quality as quality


def _plate(spike=False):
    xs, ys = np.logspace(-1, 0.7, 16), np.logspace(-2.4, -1, 12)
    rows = [{"surfactant_pct": x, "polymer_pct": y, "transmission_pct": 100 - 90 / (1 + np.exp(-(np.log10(x) - 0.3) * 6)),
             "timepoint_minutes": 10.0} for x in xs for y in ys]
    df = pd.DataFrame(rows)
    if spike:
        for i in (5, 40, 77, 120, 150):
            df.loc[i, "transmission_pct"] = 5.0 if df.loc[i, "transmission_pct"] > 50 else 95.0
    return df


def test_boundary_picks_land_near_the_clear_turbid_line():
    out = nxt.boundary_picks(_plate(), "surfactant_pct", "polymer_pct", 75.0)
    assert out["ok"] and out["boundary_found"] and out["picks"]
    assert all(35 < p["expected_t"] < 100 for p in out["picks"][:3])
    assert out["zoom"]["x_min"] < out["zoom"]["x_max"]


def test_pair_model_flags_the_unusual_pair_and_predicts_missing_ones():
    rows = []
    for p, pe in (("A", 10), ("B", 30), ("C", 50)):
        for s, se in (("X", 0), ("Y", 20), ("Z", 40)):
            if (p, s) == ("C", "Z"):
                continue
            rows.append({"polymer": p, "surfactant": s, "precipitated_pct": pe + se + (35 if (p, s) == ("A", "Y") else 0)})
    out = nxt.pair_model(rows)
    assert out["ok"] and out["gaps"][0]["polymer"] == "C" and out["gaps"][0]["surfactant"] == "Z"
    assert out["odd_pairs"][0]["polymer"] == "A" and out["odd_pairs"][0]["surfactant"] == "Y"


def test_pair_model_waits_for_enough_pairs():
    assert not nxt.pair_model([{"polymer": "A", "surfactant": "X", "precipitated_pct": 10}])["ok"]


def test_run_quality_drops_for_isolated_wells():
    clean, spiky = quality.run_quality(_plate()), quality.run_quality(_plate(spike=True))
    assert clean["score"] > spiky["score"] and spiky["outlier_wells"] >= 3
    assert any("neighbours" in r for r in spiky["reasons"])


def test_performance_file_matches_pairs_and_names():
    exps = [{"experiment_id": "e1", "experiment_name": "SLS x N3196"}, {"experiment_id": "e2", "experiment_name": "SCG x JR30M (run 2)"}]
    csv = b"Polymer,Surfactant,Wet friction\nN3196,SLS,12\nJR30M,SCG,30\nXL,SLS,5\n"
    out = perf.parse_file(csv, "r.csv", exps)
    assert out["metric"] == "Wet friction" and out["values"] == {"e1": 12.0, "e2": 30.0} and len(out["unmatched"]) == 1
