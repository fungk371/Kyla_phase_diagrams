"""Tests for the stock-solution preparation sheet (run from this folder: python -m pytest -q)."""
import pytest

import phase_prep as pr
import phase_planner as pp


def chain(overage=0.0):
    return {"overage_pct": overage, "stocks": [
        {"id": "S1", "name": "15% surfactant", "kind": "raw", "needed_g": 100,
         "components": [{"name": "Surf", "raw_active_pct": 30, "target_pct": 15}]},
        {"id": "S2", "name": "7.5% surfactant", "kind": "dilute", "parent": "S1", "target_pct": 7.5, "needed_g": 40},
        {"id": "P1", "name": "1.2% polymer", "kind": "raw", "needed_g": 0,
         "components": [{"name": "Polymer", "raw_active_pct": 100, "target_pct": 1.2}]},
        {"id": "P2", "name": "0.2% polymer", "kind": "dilute", "parent": "P1", "target_pct": 0.2, "needed_g": 30},
        {"id": "P3", "name": "0.25% polymer", "kind": "dilute", "parent": "P1", "target_pct": 0.25, "needed_g": 30},
    ]}


def by_id(sheet):
    return {s["id"]: s for s in sheet["stocks"]}


def test_parent_batch_covers_what_its_dilutions_draw():
    s = by_id(pr.prep_sheet(chain()))
    assert s["S2"]["lines"][0]["grams"] == pytest.approx(20) and s["S2"]["water_g"] == pytest.approx(20)
    assert s["S1"]["draw_g"] == pytest.approx(20) and s["S1"]["required_g"] == pytest.approx(120)
    assert s["S1"]["lines"][0]["grams"] == pytest.approx(60) and s["S1"]["water_g"] == pytest.approx(60)
    assert s["P1"]["required_g"] == pytest.approx(11.25)              # 30*0.2/1.2 + 30*0.25/1.2
    assert s["P1"]["lines"][0]["grams"] == pytest.approx(0.135, abs=1e-3)      # 11.25 g x 1.2% polymer


def test_overage_and_raw_totals():
    sheet = pr.prep_sheet(chain(overage=20))
    s = by_id(sheet)
    assert s["S2"]["required_g"] == pytest.approx(48) and s["S1"]["required_g"] == pytest.approx(120 + 24)
    assert {r["material"]: r["grams"] for r in sheet["raw_totals"]}["Surf"] == pytest.approx(72)
    assert [x["id"] for x in sheet["stocks"]].index("S1") < [x["id"] for x in sheet["stocks"]].index("S2")


def test_volume_needed_uses_density():
    spec = chain()
    spec["stocks"][1].pop("needed_g")
    spec["stocks"][1].update(needed_mL=40, density=1.05)
    assert by_id(pr.prep_sheet(spec))["S2"]["required_g"] == pytest.approx(42)


def test_actual_weights_recalculate_the_dilutions_below():
    spec = chain()
    spec["stocks"][0]["actual"] = {"components": [60.0], "water_g": 62.0}      # 122 g at 14.754%: a little weak
    sheet = pr.prep_sheet(spec)
    s = by_id(sheet)
    assert s["S1"]["actual_pct"] == pytest.approx(30 * 60 / 122, abs=1e-3) and s["S1"]["pct_source"] == "actual"
    assert s["S2"]["lines"][0]["grams"] == pytest.approx(40 * 7.5 / (30 * 60 / 122), abs=1e-3)     # about 20.33 g, not 20
    assert sheet["warnings"] == []                                                      # 122 g made still covers 100 + 20.33
    spec["stocks"][0]["actual"] = {"components": [50.0], "water_g": 50.0}      # only 100 g made
    assert any("15% surfactant" in w for w in pr.prep_sheet(spec)["warnings"])


def test_bad_sheets_are_rejected():
    spec = chain()
    spec["stocks"][1]["target_pct"] = 20
    with pytest.raises(ValueError, match="stronger"):
        pr.prep_sheet(spec)
    spec = chain()
    spec["stocks"][0].update(needed_g=100, components=[{"name": "Surf", "raw_active_pct": 10, "target_pct": 15}])
    with pytest.raises(ValueError, match="more than the batch"):
        pr.prep_sheet(spec)
    with pytest.raises(ValueError):
        pr.prep_sheet({"stocks": []})


def test_weigh_first_gives_exact_water_like_the_lab_calculator():
    spec = chain()
    spec["stocks"][3]["actual"] = {"parent_g": 8.47}                  # weighed 8.47 g of the 1.2% stock for a 0.2% solution
    s = by_id(pr.prep_sheet(spec))["P2"]
    assert s["water_to_add_g"] == pytest.approx(8.47 * (1.2 / 0.2 - 1), abs=1e-3)     # 42.35 g, as in the Excel sheet
    assert s["actual_total_g"] == pytest.approx(50.82, abs=1e-3) and s["pct"] == pytest.approx(0.2)
    spec["stocks"][0]["actual"] = {"components": [60.0]}              # single raw material weighed: water to reach 15%
    assert by_id(pr.prep_sheet(spec))["S1"]["water_to_add_g"] == pytest.approx(60.0, abs=1e-3)


def test_plan_values_and_nexus_records():
    spec = chain()
    spec["stocks"][3].update(role="PS1", batch_id="21720999")
    spec["stocks"][3]["actual"] = {"parent_g": 8.47}
    spec["stocks"][2]["batch_id"] = "21720500"
    sheet = pr.prep_sheet(spec)
    assert sheet["plan_values"] == {"PS1": {"pct": 0.2, "batch_id": "21720999", "name": "0.2% polymer"}}
    text = pr.nexus_csv("t", sheet)
    assert "21720500" in text and "21720999" in text and "42.350" in text      # parent batch, new batch, water weighed


def test_plan_gives_a_ready_sheet_and_csv(tmp_path, monkeypatch):
    plan_spec = {"surf_name": "13/2 SLS/CAPB", "poly_name": "KG30M"}
    plan = pp.plan_phase(plan_spec)
    spec = pr.spec_from_plan(plan_spec, plan, raw_active_pct=29.0)
    assert [s["id"] for s in spec["stocks"]] == ["AS2", "AS1", "PSP", "PS2", "PS1"]
    sheet = pr.prep_sheet(spec)
    assert by_id(sheet)["AS2"]["required_g"] > by_id(sheet)["AS1"]["required_g"] * 0.4
    assert "Raw materials to weigh" in pr.sheet_csv("t", sheet)
    monkeypatch.setattr(pr, "PREPS_PATH", tmp_path / "preps.json")
    saved = pr.save_prep(spec, plan_id="PLAN-1")
    assert pr.list_preps()[0]["prep_id"] == saved["prep_id"] and pr.get_prep(saved["prep_id"])["plan_id"] == "PLAN-1"
    assert pr.delete_prep(saved["prep_id"]) and pr.list_preps() == []
