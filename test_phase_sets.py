"""Tests for experimental sets (membership, status, close-out package). Run from this folder: python -m pytest -q"""
import io
import zipfile

import pytest

import phase_sets as sets


@pytest.fixture()
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(sets, "SETS_PATH", tmp_path / "phase_sets.json")
    return tmp_path


def test_first_run_builds_phase1_set_from_known_experiments(store):
    known = set(sets.PHASE1_RUNS) | {"ph_amt_scg", "ph_kg30m_sls"}
    listed = {s["id"]: s for s in sets.list_sets(known)}
    phase1 = listed["phase1-single-surfactant"]
    assert phase1["n_runs"] == 20
    assert "Coacervates in Wet Conditioning" in phase1["purpose"]
    assert (store / "phase_sets.json").exists()


def test_experiment_can_be_in_two_sets_and_deleting_a_set_keeps_the_other(store):
    a = sets.save_set({"name": "Set A", "run_ids": ["e1", "e2"]})
    b = sets.save_set({"name": "Set B", "run_ids": ["e2"]})
    names = {m["id"] for m in sets.sets_by_experiment()["e2"]}
    assert names == {a["id"], b["id"]}
    assert sets.delete_set(a["id"])
    assert [m["id"] for m in sets.sets_by_experiment()["e2"]] == [b["id"]]


def test_add_remove_runs_and_close_reopen(store):
    s = sets.save_set({"name": "My set", "purpose": "Why"})
    assert sets.add_runs(s["id"], ["e1", "e2", "e1"])["run_ids"] == ["e1", "e2"]
    assert sets.add_runs(s["id"], ["e1"], remove=True)["run_ids"] == ["e2"]
    closed = sets.set_status(s["id"], True)
    assert closed["status"] == "closed" and closed["closed_at"]
    assert sets.set_status(s["id"], False)["closed_at"] == ""
    with pytest.raises(ValueError):
        sets.save_set({"name": " "})


def test_package_needs_experiments(store):
    with pytest.raises(ValueError):
        sets.build_package({"name": "Empty"}, [])


def test_package_has_report_workbook_plots_and_csv():
    """Builds a real package from the local library when it has data (skipped on a fresh checkout)."""
    import app as site

    rows = [r for r in site._experiment_rows() if r["experiment_id"] in sets.PHASE1_RUNS[:3]]
    if len(rows) < 3:
        pytest.skip("local experiment data not available")
    content, _ = sets.build_package({"name": "Test set", "purpose": "p", "objective": "o", "status": "open"}, rows)
    names = zipfile.ZipFile(io.BytesIO(content)).namelist()
    assert any(n.endswith("_report.docx") for n in names)
    assert any(n.endswith("_data.xlsx") for n in names)
    assert any(n.endswith("_all_reads.csv") for n in names)
    assert any(n.startswith("plots/") for n in names) and "README.txt" in names
