"""Tests for the generalised coacervation phase-diagram reports (run from this folder: python -m pytest -q)."""
import itertools
import json
import sqlite3

import pandas as pd
import pytest


@pytest.fixture()
def salt_study(tmp_path, monkeypatch):
    """One experiment where polymer % and an additive (salt) % are varied; surfactant is held constant."""
    monkeypatch.chdir(tmp_path)
    import phase_store as store

    store._ensure_schema()
    levels = [0.5, 1, 2, 4, 8]
    rows = []
    for (salt_i, salt), (_poly_i, poly), tp in itertools.product(enumerate(levels), enumerate([0.01, 0.02, 0.04, 0.08]),
                                                                 [1.0, 8.0]):
        rows.append({
            "experiment_id": "E-salt", "experiment_name": "KG30M x SLS salt screen pH 5.5", "plate": 1,
            "well": f"{salt_i}-{poly}", "row": "A", "column": salt_i + 1, "surfactant_name": "SLS", "polymer_name": "KG30M",
            "water_hardness_gpg": 7.0, "volume_ADD1": salt * 250 / 10, "total_volume_uL": 250.0,
            "solution_concentrations_json": json.dumps({"AS1": 7, "ADD1": 10}),
            "surfactant_pct": 2.0, "polymer_pct": poly, "timepoint_minutes": tp,
            "transmission_pct": 95.0 - 20 * salt_i,  # more salt = more turbid
        })
    cols = [r[1] for r in sqlite3.connect(store.DB_PATH).execute("pragma table_info(measurements)") if r[1] != "id"]
    with sqlite3.connect(store.DB_PATH) as conn:
        pd.DataFrame(rows).reindex(columns=cols).to_sql("measurements", conn, if_exists="append", index=False)
    return "E-salt"


def test_only_varied_factors_are_offered_and_salt_is_derived(salt_study):
    import phase_report as report

    keys = {f["key"] for f in report.available_factors([salt_study])}
    assert keys == {"additive_pct", "polymer_pct"}


def test_report_maps_any_two_factors(salt_study):
    import phase_report as report

    result = report.build_report([salt_study], "additive_pct", "polymer_pct", 75, "equilibrium")
    assert result["ok"] and result["map_image"] and result["kinetics_image"]
    row = result["table"][0]
    assert row["precipitated_pct"] == pytest.approx(60.0)  # salt levels 3, 4, 5 of 5 are below 75 %T
    assert row["ph"] == "5.5"
    assert any("Additive / salt" in s["text"] for s in result["summary"][:1])


def test_experiment_missing_a_chosen_factor_stays_in_the_table_but_not_on_the_map(salt_study):
    import phase_report as report

    result = report.build_report([salt_study], "surfactant_pct", "polymer_pct", 75)
    assert result["ok"] and "map_image" not in result and len(result["table"]) == 1
    assert any("not both varied" in n for n in result["notes"])


def test_word_report_contains_summary_and_table(salt_study):
    import io

    import docx

    import phase_report as report

    result = report.build_report([salt_study], "additive_pct", "polymer_pct", 75)
    document = docx.Document(io.BytesIO(report.build_docx(result, "Salt screen")))
    text = "\n".join(p.text for p in document.paragraphs)
    assert "Salt screen" in text and "Hamilton STAR" in text and "What was mapped" in text
    assert "KG30M" in document.tables[0].rows[1].cells[1].text


@pytest.fixture()
def cosurfactant_series(tmp_path, monkeypatch):
    """Two plates of the same system at 0 % and 25 % co-surfactant share: a 3-variable study."""
    monkeypatch.chdir(tmp_path)
    import phase_grid as grid
    import phase_store as store

    store._ensure_schema()
    design = grid.design("polymer_fastest")
    rows = []
    for eid, share in (("E-0", 0.0), ("E-25", 25.0)):
        for tp in (2.0, 9.0):
            frame = design.copy()
            frame["transmission_pct"] = 40.0 + 15 * (share / 25) + 10 * frame["surfactant_pct"].rank(pct=True)
            frame["experiment_id"], frame["experiment_name"] = eid, f"{100 - share:g}/{share:g} Rhamnolipid CAPB x AMT"
            frame["surfactant_name"], frame["cosurfactant_name"], frame["polymer_name"] = "Rhamnolipid", "CAPB", "AMT"
            frame["cosurfactant_pct"] = frame["surfactant_pct"] * share / (100 - share)
            frame["timepoint_minutes"], frame["water_hardness_gpg"], frame["total_volume_uL"] = tp, 7.0, 250.0
            rows.append(frame)
    cols = [r[1] for r in sqlite3.connect(store.DB_PATH).execute("pragma table_info(measurements)") if r[1] != "id"]
    with sqlite3.connect(store.DB_PATH) as conn:
        pd.concat(rows).reindex(columns=cols).to_sql("measurements", conn, if_exists="append", index=False)
    return ["E-0", "E-25"]


def test_third_variable_is_offered_and_gives_3d_map(cosurfactant_series):
    import phase_report as report

    assert [(s["key"], s["levels"]) for s in report.series_factors(cosurfactant_series)] == [("cosurf_share_pct", [0.0, 25.0])]
    result = report.build_report(cosurfactant_series, "surfactant_pct", "polymer_pct", 75, zk="cosurf_share_pct")
    assert result["ok"] and result["map_image"] and len(result["map3d_images"]) == 1
    assert result["map3d_images"][0]["levels"] == [0.0, 25.0]
    assert any(s["title"].startswith("Effect of co-surfactant share") for s in result["summary"])
    only_3d = report.build_report(cosurfactant_series, zk="cosurf_share_pct", view="3d")
    assert "map_image" not in only_3d and only_3d["map3d_images"]
    assert "map3d_images" not in report.build_report(cosurfactant_series)
    assert report.build_report(cosurfactant_series, zk="surfactant_pct")["ok"] is False


def test_grid_layout_is_detected_from_a_smooth_plate_and_key_is_parsed():
    import phase_grid as grid

    for layout in grid.LAYOUTS:
        frame = grid.design(layout)
        frame["transmission_pct"] = 100 * frame["surfactant_pct"].rank(pct=True) * 0.5 + 40 * frame["polymer_pct"].rank(pct=True)
        assert grid.detect_layout(frame[["plate", "well", "transmission_pct"]]) == layout
    assert grid.guess_from_key("20260306 Rham_CAPB_75_25_AMT_7gpg") == {
        "surfactant": "Rhamnolipid", "cosurfactant": "CAPB", "cosurf_share_pct": 25.0, "polymer": "AMT", "hardness_gpg": 7.0}
    assert grid.surfactant_label("Rhamnolipid", "CAPB", 25, "7") == "75/25 Rhamnolipid/CAPB pH 7"
