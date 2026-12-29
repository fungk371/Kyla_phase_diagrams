"""Tests for the phase-diagram site (run from this folder: python -m pytest -q)."""
import io
import json
import sqlite3

import openpyxl
import pandas as pd
import pytest

import phase_planner as pp

# Stock values that reproduce "20261116 Phase Diagram template.xlsx" (a prior AOS study)
TEMPLATE = {"PS1_pct": 0.2050495964, "PS2_pct": 0.2462974974, "AS1_pct": 6.986843077, "AS2_pct": 15.3}


def test_reproduces_lab_template_rows():
    plan = pp.plan_phase(TEMPLATE)
    first, last = plan["rows"][0], plan["rows"][-1]
    assert plan["n_wells"] == 192 and plan["n_plates"] == 2
    assert first["SW1"] == pytest.approx(240.11371559891785, abs=1e-6)
    assert last["SW1"] == pytest.approx(66.79738918725172, abs=1e-6)
    assert all(sum(r[c] for c in pp.VOLUME_COLUMNS) == pytest.approx(250) for r in plan["rows"])


def test_well_order_and_default_stocks_are_valid():
    plan = pp.plan_phase({})                       # 13/2 blend defaults: 7%/15% and 0.2%/0.25%
    assert not plan["errors"]
    assert [r["well"] for r in plan["rows"][:2]] == ["A1", "B1"] and plan["rows"][96]["plate"] == 2
    assert max(r["SW1"] for r in plan["rows"]) <= 250


def test_weak_stock_blocks_workbook():
    plan = pp.plan_phase({**TEMPLATE, "AS2_pct": 3.0})
    assert plan["errors"]
    with pytest.raises(ValueError):
        pp.build_workbook(plan)


def test_batch_ids_reach_nexus_id_column_and_warn_when_missing():
    plan = pp.plan_phase({**TEMPLATE, "AS1_id": " b-20261116-01001 ", "PS1_id": "oops"})
    assert plan["ids"]["AS1"] == "B-20261116-01001"
    text = " ".join(plan["warnings"])
    assert "AS2" in text and "no Batch ID" in text and "'OOPS' does not look like" in text
    ws = openpyxl.load_workbook(io.BytesIO(pp.build_workbook(plan)))["Test Solutions"]
    assert ws["B5"].value == "B-20261116-01001" and ws["B2"].value is None
    assert [c.value for c in ws[1]][:5] == ["Solution", "Nexus_ID", "Description", "Concentration", "Units"]


def test_plans_saved_in_the_same_second_get_unique_ids(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    import phase_data as pd_
    ids = {pd_.save_plan({"experiment_name": n}, {})["plan_id"] for n in "ABC"}
    assert len(ids) == 3 and len(pd_.list_plans()) == 3


def test_recipes():
    assert pp.dilution_recipe(15, 7, 100) == {"parent_g": 46.667, "diluent_g": 53.333}
    blend = pp.blend_recipe([{"name": "SLS", "raw_active_pct": 26, "target_active_pct": 13},
                             {"name": "CAPB", "raw_active_pct": 30, "target_active_pct": 2}], 100)
    assert blend["components"][0]["raw_g"] == pytest.approx(50.0)


def test_ingest_stores_nexus_ids_and_export_is_traceable(tmp_path, monkeypatch):
    """Planned workbook -> ingest -> modeling export keeps batch ids, worksheet and plan."""
    monkeypatch.chdir(tmp_path)
    import ingest_experiment as ing
    import phase_data as pd_
    import phase_store as store

    plan = pp.plan_phase({**TEMPLATE, "AS1_id": "21715543", "AS2_id": "B-20261116-01002",   # an all-digit FIS number and a B- id
                          "PS1_id": "B-20261116-01003", "PS2_id": "B-20261116-01004",
                          "surf_name": "SLS", "poly_name": "KG30M"})
    xlsx = tmp_path / "plan.xlsx"
    xlsx.write_bytes(pp.build_workbook(plan))
    comps = ing.read_compositions(str(xlsx))
    stored = json.loads(comps["solution_concentrations_json"].iloc[0])
    assert stored["_nexus_ids"]["AS1"] == "21715543" and stored["AS1"] == pytest.approx(6.986843077)   # not "21715543.0"

    store._ensure_schema()
    rows = comps.head(4).copy()
    rows["experiment_id"], rows["experiment_name"] = "E1", "Exp one"
    rows["timepoint_minutes"], rows["transmission_pct"] = 1.0, [90.0, 60.0, 20.0, 99.0]
    cols = [r[1] for r in sqlite3.connect(store.DB_PATH).execute("pragma table_info(measurements)")
            if r[1] != "id"]
    with sqlite3.connect(store.DB_PATH) as conn:
        pd.DataFrame({c: rows[c] if c in rows else None for c in cols}).to_sql(
            "measurements", conn, if_exists="append", index=False)
    store.set_experiment_nexus("E1", "WS-20261116-00001")
    pd_.link_plan("E1", pd_.save_plan(plan["spec"], {})["plan_id"])

    table = pd_.modeling_export(["E1"], threshold=75)
    assert len(table) == 4
    assert set(table["stock_AS1_batch"]) == {"21715543"}
    assert set(table["nexus_worksheet_id"]) == {"WS-20261116-00001"} and table["plan_id"].iloc[0].startswith("PLAN-")
    assert list(table["precipitated"]) == [0, 1, 1, 0] and table["absorbance"].iloc[0] == pytest.approx(0.0457, abs=1e-3)
    assert pd_.experiment_details("E1")["stock_ids"]["PS2"] == "B-20261116-01004"


def test_set_keeps_key_contacts_and_report_shows_them(tmp_path, monkeypatch):
    import phase_sets as ps
    monkeypatch.chdir(tmp_path)
    saved = ps.save_set({"name": "Phase 1", "contacts": "Kyla Fung (fung.k.1@pg.com)", "outcome": "Surfactant drives it"})
    assert ps.load_all()[saved["id"]]["contacts"].startswith("Kyla Fung")
    assert ("Key contacts", "Kyla Fung (fung.k.1@pg.com)") in ps.intro_fields(saved, 0)
