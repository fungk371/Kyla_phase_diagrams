"""Coacervation Phase Diagrams - plan, run, upload and analyze coacervation phase-diagram experiments.

Run locally:  python app.py   ->  http://localhost:5003
BeautyFast starts ``app:app`` on port 5000 (see build-config.yaml).
"""
from __future__ import annotations

import io
import os
import re
import shutil
import sys
import tempfile
import traceback
from pathlib import Path

from phase_storage import DATA_DIR, install_storage, prepare_runtime

# The ingest code prints a check mark; a Windows console (cp1252) cannot encode it and would fail the request.
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

prepare_runtime()
os.chdir(DATA_DIR)

import pandas as pd  # noqa: E402
from flask import Flask, jsonify, render_template, request, send_file  # noqa: E402

import phase_access  # noqa: E402
import phase_blob as blob  # noqa: E402
import phase_data as data  # noqa: E402
import phase_grid as grid  # noqa: E402
import phase_naming as naming  # noqa: E402
import phase_nexus as nexus  # noqa: E402
import phase_next as nextrun  # noqa: E402
import phase_perf as perf  # noqa: E402
import phase_planner as planner  # noqa: E402
import phase_prep as prep  # noqa: E402
import phase_quality as quality  # noqa: E402
import phase_report as report  # noqa: E402
import phase_sets as sets  # noqa: E402
import phase_store as store  # noqa: E402
import phase_upload as upload  # noqa: E402

UPLOADS_DIR = Path("uploads")  # design workbooks kept with their experiment, for adding reads later

app = Flask(__name__, template_folder=str(Path(__file__).resolve().parent / "templates"))
XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _json():
    return request.get_json(force=True, silent=True) or {}


def _fail(exc: Exception, status: int = 200, trace: bool = False):
    body = {"ok": False, "error": str(exc)}
    if trace:
        body["trace"] = traceback.format_exc()
    return jsonify(body), status


def _stem(name: str, fallback: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", str(name or "")).strip("._")[:80] or fallback


@app.route("/")
def index():
    return render_template("index.html")


# --------------------------------------------------------------------------- #
# 1. Plan
# --------------------------------------------------------------------------- #
def _plan_summary(plan: dict) -> dict:
    return {"n_wells": plan["n_wells"], "n_plates": plan["n_plates"],
            "stocks": plan["stocks"], "ids": plan["ids"],
            "surf_range": [plan["surf_levels"][0], plan["surf_levels"][-1]],
            "poly_range": [plan["poly_levels"][0], plan["poly_levels"][-1]]}


@app.route("/api/plan/preview", methods=["POST"])
def plan_preview():
    try:
        plan = planner.plan_phase(_json())
        csv = planner.design_csv(plan)
        out = {k: plan[k] for k in ("errors", "warnings", "suggestions", "stocks", "ids", "prep",
                                    "recipes", "n_wells", "n_plates", "total_volume_uL")}
        out.update(ok=True, preview=plan["rows"][:48], design_csv=csv)
        return jsonify(out)
    except ValueError as exc:
        return _fail(exc)
    except Exception as exc:  # noqa: BLE001
        return _fail(exc, trace=True)


@app.route("/api/plan/save", methods=["POST"])
def plan_save():
    try:
        body = _json()
        spec = body.get("spec") or {}
        plan = planner.plan_phase(spec)
        saved = data.save_plan(spec, _plan_summary(plan), body.get("worksheet_id", ""),
                               body.get("notes", ""), body.get("plan_id", ""))
        return jsonify({"ok": True, "plan_id": saved["plan_id"], "errors": plan["errors"]})
    except ValueError as exc:
        return _fail(exc)
    except Exception as exc:  # noqa: BLE001
        return _fail(exc, trace=True)


@app.route("/api/plan/xlsx", methods=["POST"])
def plan_xlsx():
    try:
        body = _json()
        spec = body.get("spec") or {}
        plan = planner.plan_phase(spec)
        payload = planner.build_workbook(plan)
        if body.get("plan_id"):
            data.mark_plan_status(body["plan_id"], "input sheet built")
        name = _stem(spec.get("experiment_name"), "phase_diagram") + "_volumes.xlsx"
        return send_file(io.BytesIO(payload), mimetype=XLSX_MIME, as_attachment=True,
                         download_name=name)
    except ValueError as exc:
        return _fail(exc, 400)
    except Exception as exc:  # noqa: BLE001
        return _fail(exc, 500)


@app.route("/api/plan/csv", methods=["POST"])
def plan_csv():
    try:
        spec = (_json().get("spec") or {})
        plan = planner.plan_phase(spec)
        name = _stem(spec.get("experiment_name"), "phase_diagram") + "_design.csv"
        return send_file(io.BytesIO(planner.design_csv(plan).encode("utf-8")), mimetype="text/csv",
                         as_attachment=True, download_name=name)
    except ValueError as exc:
        return _fail(exc, 400)
    except Exception as exc:  # noqa: BLE001
        return _fail(exc, 500)


@app.route("/api/plans")
def plans_list():
    return jsonify({"ok": True, "plans": data.list_plans()})


@app.route("/api/plan/<plan_id>")
def plan_get(plan_id):
    plan = data.get_plan(plan_id)
    return jsonify({"ok": bool(plan), "plan": plan, "error": "" if plan else "Plan not found."})


@app.route("/api/plan/delete", methods=["POST"])
def plan_delete():
    return jsonify({"ok": data.delete_plan(str(_json().get("plan_id", "")))})


@app.route("/api/blend", methods=["POST"])
def blend():
    try:
        body = _json()
        return jsonify({"ok": True, **planner.blend_recipe(body.get("components") or [],
                                                           float(body.get("batch_g", 100)))})
    except (ValueError, TypeError, KeyError) as exc:
        return _fail(exc)


# --------------------------------------------------------------------------- #
# 1b. Prepare stock solutions
# --------------------------------------------------------------------------- #
@app.route("/api/prep/calc", methods=["POST"])
def prep_calc():
    try:
        return jsonify({"ok": True, **prep.prep_sheet(_json().get("spec") or {})})
    except (ValueError, TypeError, KeyError) as exc:
        return _fail(exc)


@app.route("/api/prep/from_plan", methods=["POST"])
def prep_from_plan():
    try:
        body = _json()
        plan_spec = body.get("spec") or {}
        plan = planner.plan_phase(plan_spec)
        return jsonify({"ok": True, "spec": prep.spec_from_plan(plan_spec, plan, float(body.get("raw_active_pct") or 100))})
    except (ValueError, TypeError, KeyError) as exc:
        return _fail(exc)


@app.route("/api/prep/csv", methods=["POST"])
def prep_csv():
    try:
        spec = _json().get("spec") or {}
        text = prep.sheet_csv(spec.get("name") or "stock preparation", prep.prep_sheet(spec))
        return send_file(io.BytesIO(text.encode("utf-8-sig")), mimetype="text/csv", as_attachment=True,
                         download_name=_stem(spec.get("name"), "stock_preparation") + "_prep.csv")
    except (ValueError, TypeError, KeyError) as exc:
        return _fail(exc, 400)


@app.route("/api/prep/nexus_csv", methods=["POST"])
def prep_nexus_csv():
    try:
        body = _json()
        spec = body.get("spec") or {}
        text = prep.nexus_csv(spec.get("name") or "stock preparation", prep.prep_sheet(spec), str(body.get("prepared_by") or ""))
        return send_file(io.BytesIO(text.encode("utf-8-sig")), mimetype="text/csv", as_attachment=True,
                         download_name=_stem(spec.get("name"), "stock_preparation") + "_nexus_records.csv")
    except (ValueError, TypeError, KeyError) as exc:
        return _fail(exc, 400)


@app.route("/api/prep/save", methods=["POST"])
def prep_save():
    try:
        body = _json()
        spec = body.get("spec") or {}
        prep.prep_sheet(spec)  # refuse to save a sheet that does not calculate
        saved = prep.save_prep(spec, body.get("prep_id", ""), body.get("plan_id", ""), body.get("notes", ""))
        return jsonify({"ok": True, "prep_id": saved["prep_id"]})
    except (ValueError, TypeError, KeyError) as exc:
        return _fail(exc)


@app.route("/api/preps")
def prep_list():
    return jsonify({"ok": True, "preps": prep.list_preps()})


@app.route("/api/prep/<prep_id>")
def prep_get(prep_id):
    found = prep.get_prep(prep_id)
    return jsonify({"ok": bool(found), "prep": found, "error": "" if found else "Preparation sheet not found."})


@app.route("/api/prep/delete", methods=["POST"])
def prep_delete():
    return jsonify({"ok": prep.delete_prep(str(_json().get("prep_id", "")))})


# --------------------------------------------------------------------------- #
# 2. Upload + manage experiments
# --------------------------------------------------------------------------- #
def _experiment_rows() -> list[dict]:
    rows = store.list_experiments()
    for row in rows:
        row["plan_id"] = data.plan_for_experiment(str(row["experiment_id"]))
    rows = data.enrich_library(rows)
    membership = sets.sets_by_experiment({str(r["experiment_id"]) for r in rows})
    hidden = quality.archived()
    for row in rows:
        mine = membership.get(str(row["experiment_id"]), [])
        row["set_ids"], row["set_names"] = [m["id"] for m in mine], [m["name"] for m in mine]
        row["archived"] = str(row["experiment_id"]) in hidden
        row["archive_reason"] = hidden.get(str(row["experiment_id"]), {}).get("reason", "")
    return rows


@app.route("/api/experiments")
def experiments():
    try:
        return jsonify({"ok": True, "experiments": _experiment_rows(), "types": data.EXPERIMENT_TYPES})
    except Exception as exc:  # noqa: BLE001
        return _fail(exc, trace=True)


@app.route("/api/experiment/<path:experiment_id>")
def experiment_details(experiment_id):
    try:
        details = data.experiment_details(experiment_id)
        return jsonify({"ok": bool(details), "details": details,
                        "timepoints": store.timepoints(experiment_id)})
    except Exception as exc:  # noqa: BLE001
        return _fail(exc, trace=True)


# ---- experimental sets and close-out ---------------------------------------- #
def _set_or_error(set_id: str):
    known = {str(r["experiment_id"]) for r in store.list_experiments()}
    found = sets.load_all(known).get(str(set_id))
    return found, known


@app.route("/api/sets")
def sets_list():
    try:
        known = {str(r["experiment_id"]) for r in store.list_experiments()}
        return jsonify({"ok": True, "sets": sets.list_sets(known)})
    except Exception as exc:  # noqa: BLE001
        return _fail(exc, trace=True)


@app.route("/api/sets/save", methods=["POST"])
def sets_save():
    try:
        body = _json()
        saved = sets.save_set(body.get("fields") or {}, str(body.get("set_id", "")).strip())
        return jsonify({"ok": True, "set": saved})
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)})
    except Exception as exc:  # noqa: BLE001
        return _fail(exc, trace=True)


@app.route("/api/sets/runs", methods=["POST"])
def sets_runs():
    try:
        body = _json()
        saved = sets.add_runs(str(body.get("set_id", "")), body.get("run_ids") or [], bool(body.get("remove")))
        return jsonify({"ok": True, "set": saved})
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)})
    except Exception as exc:  # noqa: BLE001
        return _fail(exc, trace=True)


@app.route("/api/sets/delete", methods=["POST"])
def sets_delete():
    ok = sets.delete_set(str(_json().get("set_id", "")))
    return jsonify({"ok": ok, "error": "" if ok else "That set no longer exists."})


@app.route("/api/sets/close", methods=["POST"])
def sets_close():
    try:
        body = _json()
        return jsonify({"ok": True, "set": sets.set_status(str(body.get("set_id", "")), bool(body.get("closed", True)))})
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)})


@app.route("/api/sets/package", methods=["POST"])
def sets_package():
    """Word report + Excel workbook + plots + all reads, zipped for the Nexus worksheet."""
    try:
        body = _json()
        found, known = _set_or_error(body.get("set_id", ""))
        if not found:
            return jsonify({"ok": False, "error": "Pick an experimental set."}), 400
        rows = [r for r in _experiment_rows() if r["experiment_id"] in found["run_ids"]]
        when = body.get("when", "equilibrium")
        if when not in ("equilibrium", "last", "cutoff"):
            when = float(when)
        content, _result = sets.build_package(
            found, rows, str(body.get("x") or "surfactant_pct"), str(body.get("y") or "polymer_pct"),
            float(body.get("threshold", 75)), when, float(body.get("cutoff_min", 46)),
                str(body.get("group_by") or "polymer"), perf.analyse(found["id"], found["run_ids"], float(body.get("threshold", 75))))
        return send_file(io.BytesIO(content), mimetype="application/zip", as_attachment=True,
                         download_name=f"{sets.file_stem(found['name'])}_closeout.zip")
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:  # noqa: BLE001
        return _fail(exc, 500)


@app.route("/api/sets/verify", methods=["POST"])
def sets_verify():
    """Check the set's worksheet and every stock batch ID used by its experiments in Nexus."""
    try:
        found, _known = _set_or_error(_json().get("set_id", ""))
        if not found:
            return jsonify({"ok": False, "error": "Pick an experimental set."})
        ids: list[str] = []
        for run in found["run_ids"]:
            ids += list((data.experiment_details(run).get("stock_ids") or {}).values())
        ids = sorted({i for i in ids if i})
        if not ids and not found.get("worksheet_id"):
            return jsonify({"ok": False, "error": "No batch IDs or Nexus worksheet are recorded for this set yet. "
                                                  "Add the worksheet above, or batch IDs on the Plan tab."})
        return jsonify(nexus.verify(ids, found.get("worksheet_id", "")))
    except Exception as exc:  # noqa: BLE001
        return _fail(exc)


@app.route("/api/sets/perf", methods=["POST"])
def sets_perf_upload():
    """Link a performance-results file (CSV/Excel: polymer + surfactant or experiment, and one numeric column) to a set."""
    try:
        set_id = str(request.form.get("set_id", "")).strip()
        found, _known = _set_or_error(set_id)
        upload_file = request.files.get("file")
        if not found or not upload_file:
            return jsonify({"ok": False, "error": "Pick a set and a results file."})
        members = [r for r in _experiment_rows() if r["experiment_id"] in found["run_ids"]]
        linked = perf.parse_file(upload_file.read(), upload_file.filename or "results.csv", members)
        if not linked["values"]:
            return jsonify({"ok": False, "error": "No rows matched the experiments in this set. Use the experiment names "
                            "(or polymer and surfactant columns) exactly as shown in the library."})
        perf.save(set_id, linked)
        return jsonify({"ok": True, "metric": linked["metric"], "matched": len(linked["values"]),
                        "unmatched": linked["unmatched"][:10]})
    except Exception as exc:  # noqa: BLE001
        return jsonify({"ok": False, "error": f"Could not read that file: {exc}"})


@app.route("/api/sets/perf/remove", methods=["POST"])
def sets_perf_remove():
    perf.remove(str(_json().get("set_id", "")))
    return jsonify({"ok": True})


@app.route("/api/sets/perf/analysis")
def sets_perf_analysis():
    """Coacervation vs the linked performance result (read-only, so viewers may open it)."""
    try:
        found, _known = _set_or_error(request.args.get("set_id", ""))
        if not found:
            return jsonify({"ok": False, "error": "Pick an experimental set."})
        return jsonify(perf.analyse(found["id"], found["run_ids"], float(request.args.get("threshold", 75))))
    except Exception as exc:  # noqa: BLE001
        return _fail(exc, trace=True)


@app.route("/api/difference", methods=["POST"])
def difference():
    try:
        body = _json()
        ids = [str(i) for i in body.get("experiment_ids") or []]
        if len(ids) != 2:
            return jsonify({"ok": False, "error": "Tick exactly two experiments to compare."})
        when = body.get("when", "equilibrium")
        if when not in ("equilibrium", "last", "cutoff"):
            when = float(when)
        return jsonify(report.build_difference(ids[0], ids[1], str(body.get("x") or "surfactant_pct"),
                                               str(body.get("y") or "polymer_pct"), float(body.get("threshold", 75)),
                                               when, float(body.get("cutoff_min", 46))))
    except Exception as exc:  # noqa: BLE001
        return _fail(exc, trace=True)


@app.route("/api/next", methods=["POST"])
def next_runs():
    """What to run next (beta): boundary picks per map and pair-level advice across the selection."""
    try:
        body = _json()
        when = body.get("when", "equilibrium")
        if when not in ("equilibrium", "last", "cutoff"):
            when = float(when)
        return jsonify(nextrun.recommend(body.get("experiment_ids") or [], str(body.get("x") or "surfactant_pct"),
                                         str(body.get("y") or "polymer_pct"), float(body.get("threshold", 75)), when,
                                         float(body.get("cutoff_min", 46))))
    except Exception as exc:  # noqa: BLE001
        return _fail(exc, trace=True)


@app.route("/api/quality")
def quality_all():
    """Run-quality score and missing details for every experiment (method owner)."""
    try:
        return jsonify({"ok": True, "rows": quality.score_all(_experiment_rows())})
    except Exception as exc:  # noqa: BLE001
        return _fail(exc, trace=True)


@app.route("/api/archive", methods=["POST"])
def archive():
    """Hide (or restore) experiments such as tests and failed runs. Nothing is deleted."""
    try:
        body = _json()
        ids = [str(i) for i in body.get("experiment_ids") or [] if str(i).strip()]
        if not ids:
            return jsonify({"ok": False, "error": "Select at least one experiment."})
        quality.set_archived(ids, bool(body.get("archived", True)), str(body.get("reason", "")))
        return jsonify({"ok": True, "experiments": _experiment_rows()})
    except Exception as exc:  # noqa: BLE001
        return _fail(exc, trace=True)


@app.route("/api/experiment_tags", methods=["POST"])
def experiment_tags():
    """Edit type / pH / water / tags for one or many experiments (empty value = auto-detect)."""
    try:
        body = _json()
        ids = [str(i) for i in body.get("experiment_ids") or [] if str(i).strip()]
        if not ids:
            return jsonify({"ok": False, "error": "Select at least one experiment."})
        data.update_tags(ids, body.get("set") or {}, data.split_tags(body.get("add_tags")),
                         data.split_tags(body.get("remove_tags")))
        return jsonify({"ok": True, "experiments": _experiment_rows()})
    except Exception as exc:  # noqa: BLE001
        return _fail(exc, trace=True)


# ---- upload: loose files and zip folders from the lab computer ------------- #
def _stored_workbook(experiment_id: str) -> Path:
    return UPLOADS_DIR / (_stem(experiment_id, "experiment") + ".xlsx")


def _plan_for_workbook(summary: dict) -> str:
    """Saved plan whose polymer and stock concentrations match an uploaded Excel sheet."""
    def close(a, b):
        try:
            return abs(float(a) - float(b)) <= 1e-3 * max(abs(float(b)), 1e-9)
        except (TypeError, ValueError):
            return False

    matches = []
    for item in data.list_plans():
        plan = data.get_plan(item["plan_id"])
        spec = plan["spec"]
        poly = str(summary["desc"].get("PS1") or "").strip().lower()
        if poly and poly == str(spec.get("poly_name", "")).strip().lower() and all(
                close(summary["conc"].get(k), spec.get(f"{k}_pct")) for k in ("AS1", "AS2", "PS1", "PS2")
                if spec.get(f"{k}_pct") not in (None, "")):
            matches.append((bool(item["experiments"]), item["plan_id"]))
    return sorted(matches)[0][1] if matches else ""


@app.route("/api/upload/scan", methods=["POST"])
def upload_scan():
    """Read loose files and/or zips, group the plate-reader files into experiments, suggest matches."""
    try:
        files = [f for f in request.files.getlist("files") if f and f.filename]
        if not files:
            return jsonify({"ok": False, "error": "Choose the Excel sheet and/or the plate-reader files, or a .zip."})
        token, folder = upload.new_session()
        notes = upload.save_uploads(files, folder)
        found = upload.scan(folder)
        if not found["groups"]:
            return jsonify({"ok": False, "error": "No plate-reader .txt files found. Expected names like "
                            "'<experiment> 17.01247 001-096.txt' (read time, then the plate half)."})
        library = {r["experiment_id"]: r for r in _experiment_rows()}
        names = {i: r.get("experiment_name") or i for i, r in library.items()}
        summaries = {n: upload.workbook_summary(folder / n) for n in found["workbooks"]}
        plans = {p["plan_id"]: p["name"] for p in data.list_plans()}
        groups = []
        for g in found["groups"]:
            book = upload.best_match(g["key"], {n: n for n in found["workbooks"]})
            if not book and len(found["workbooks"]) == 1 and len(found["groups"]) == 1:
                book = found["workbooks"][0]
            existing_id = upload.best_match(book or g["key"], names) or upload.best_match(g["key"], names)
            plan_id = data.plan_for_experiment(existing_id) if existing_id else ""
            if not plan_id and book:
                plan_id = _plan_for_workbook(summaries[book])
            plan = data.get_plan(plan_id) if plan_id else None
            sources = []
            if book:
                sources.append({"value": "upload:" + book, "label": f"Uploaded sheet: {book}"})
            if existing_id and _stored_workbook(existing_id).exists():
                sources.append({"value": "stored", "label": "Sheet saved with this experiment"})
            if plan_id:
                sources.append({"value": "plan", "label": f"Rebuild the sheet from plan {plan_id}"})
            sources.append({"value": "grid", "label": grid.SOURCE_LABEL})
            new_id = (Path(book).stem if book else g["key"])
            spec = (plan or {}).get("spec", {})
            groups.append({
                **g, "experiment_id": existing_id or new_id, "existing": bool(existing_id),
                "name": names.get(existing_id) or (plan or {}).get("name") or new_id,
                "plan_id": plan_id, "sources": sources,
                "excel_source": next((s["value"] for s in sources if s["value"] != "grid"), ""),
                "guess": grid.guess_from_key(g["key"]),
                "worksheet_id": (plan or {}).get("worksheet_id", ""),
                "type": spec.get("exp_type") if spec.get("exp_type") not in (None, data.AUTO) else "",
                "ph": spec.get("ph", ""), "water": spec.get("water_label", ""), "tags": spec.get("tags", ""),
                "existing_timepoints": store.timepoints(existing_id) if existing_id else [],
            })
        return jsonify({"ok": True, "token": token, "groups": groups, "notes": notes, "ignored": found["ignored"],
                        "workbooks": found["workbooks"], "plans": plans, "types": data.EXPERIMENT_TYPES})
    except upload.UploadError as exc:
        return _fail(exc)
    except Exception as exc:  # noqa: BLE001
        return _fail(exc, trace=True)


def _ingest_group(folder: Path, group: dict, item: dict) -> dict:
    experiment_id = str(item.get("experiment_id") or "").strip()
    if not experiment_id:
        raise ValueError("Experiment id is empty.")
    plan_id = str(item.get("plan_id") or "").strip()
    plan = data.get_plan(plan_id) if plan_id else None
    existing = {str(r["experiment_id"]): r for r in store.list_experiments()}.get(experiment_id)
    before = set(store.timepoints(experiment_id)) if existing else set()

    work = Path(tempfile.mkdtemp(prefix="phase_"))
    source = str(item.get("excel_source") or "")
    if source.startswith("upload:") and (folder / source[7:]).is_file() and source[7:] in upload.scan(folder)["workbooks"]:
        workbook = folder / source[7:]
    elif source == "stored" and _stored_workbook(experiment_id).exists():
        workbook = _stored_workbook(experiment_id)
    elif source == "plan" and plan:
        workbook = work / (_stem(experiment_id, "experiment") + ".xlsx")
        workbook.write_bytes(planner.build_workbook(planner.plan_phase(plan["spec"])))
    elif source == "grid":
        workbook = None
    else:
        raise ValueError("No volumes sheet available. Upload the Excel sheet that was run, or pick a saved plan to rebuild it.")
    txt_dir = work / "transmission"
    txt_dir.mkdir()
    for name in group["files"]:
        shutil.copy2(folder / name, txt_dir / name)

    name = (existing or {}).get("experiment_name") or str(item.get("name") or "").strip() or (plan or {}).get("name") or experiment_id
    if workbook is None:
        spec = item.get("grid") or {}
        if not str(spec.get("surfactant") or "").strip() or not str(spec.get("polymer") or "").strip():
            raise ValueError("Enter the surfactant and the polymer for a run without a volumes sheet.")
        store._ensure_schema()
        cosurf = str(spec.get("cosurfactant") or "").strip()
        share = float(spec.get("cosurf_share_pct") or 0) if cosurf else 0.0
        grid_info = grid.ingest_standard_grid(
            store.DB_PATH, experiment_id, name, txt_dir,
            surfactant_label_text=grid.surfactant_label(str(spec["surfactant"]).strip(), cosurf, share, str(item.get("ph") or spec.get("ph") or "")),
            polymer=str(spec["polymer"]).strip(), cosurfactant=cosurf, cosurf_share_pct=share,
            hardness_gpg=float(spec.get("hardness_gpg") or 7.0))
    else:
        store.ingest(workbook, txt_dir, experiment_id, name)
        UPLOADS_DIR.mkdir(exist_ok=True)
        if workbook.resolve() != _stored_workbook(experiment_id).resolve():
            shutil.copy2(workbook, _stored_workbook(experiment_id))

    worksheet = str(item.get("worksheet_id") or "").strip()
    if worksheet:
        store.set_experiment_nexus(experiment_id, worksheet)
    if plan_id:
        data.link_plan(experiment_id, plan_id)
        if not existing:
            data.apply_plan_meta(experiment_id, plan["spec"])
    fields = {k: item.get(k) for k in ("type", "ph", "water") if str(item.get(k) or "").strip()}
    data.update_tags([experiment_id], fields, data.split_tags(item.get("tags")))
    after = store.timepoints(experiment_id)
    store.set_experiment_meta(experiment_id, n_reads=len(after))
    if not existing:
        naming.apply([experiment_id])
        name = next((r["name"] for r in naming.preview() if r["experiment_id"] == experiment_id), name)

    details = data.experiment_details(experiment_id)
    warnings = []
    if workbook is None:
        warnings.append("No volumes sheet: concentrations come from the standard 16 x 12 design (" +
                        grid.LAYOUT_TEXT[grid_info["layout"]] + "); stock volumes and batch ids are empty")
    used = [k for k, v in (details.get("stocks") or {}).items() if v and k in ("AS1", "AS2", "PS1", "PS2")]
    missing = [k for k in used if k not in (details.get("stock_ids") or {})]
    if missing:
        warnings.append("No Nexus_ID in the sheet for: " + ", ".join(missing))
    if not details.get("worksheet_id"):
        warnings.append("No Nexus worksheet linked yet")
    row = next((r for r in _experiment_rows() if r["experiment_id"] == experiment_id), {})
    warnings += [g[0].upper() + g[1:] + " (set it in Library)" for g in quality.missing_details(row)
                 if g.startswith(("pH", "water", "polymer", "surfactant"))]
    return {"ok": True, "key": group["key"], "experiment_id": experiment_id, "name": name,
            "added_reads": [round(t, 2) for t in after if t not in before], "total_reads": len(after),
            "replaced_reads": [round(t, 2) for t in after if t in before and any(abs(t - x) < 1e-6 for x in group["timepoints"])],
            "wells": details.get("wells"), "warnings": warnings}


@app.route("/api/upload/commit", methods=["POST"])
def upload_commit():
    try:
        body = _json()
        folder = upload.session_dir(body.get("token"))
        groups = {g["key"]: g for g in upload.scan(folder)["groups"]}
        results = []
        for item in body.get("groups") or []:
            group = groups.get(item.get("key"))
            if group is None:
                results.append({"ok": False, "key": item.get("key"), "error": "Files for this group were not found."})
                continue
            try:
                results.append(_ingest_group(folder, group, item))
            except Exception as exc:  # noqa: BLE001 - report per group, keep going
                results.append({"ok": False, "key": group["key"], "error": str(exc)})
        return jsonify({"ok": True, "results": results, "experiments": _experiment_rows()})
    except upload.UploadError as exc:
        return _fail(exc)
    except Exception as exc:  # noqa: BLE001
        return _fail(exc, trace=True)


@app.route("/api/rename", methods=["POST"])
def rename():
    body = _json()
    experiment_id = str(body.get("experiment_id", "")).strip()
    name = str(body.get("name", "")).strip()
    if not name:
        return jsonify({"ok": False, "error": "New name is empty."})
    ok = store.rename_experiment(experiment_id, name)
    if ok and "description" in body:
        store.set_experiment_description(experiment_id, str(body.get("description") or ""))
    return jsonify({"ok": ok, "error": "" if ok else "Experiment not found."})


@app.route("/api/names/preview")
def names_preview():
    """Old name -> standard name + description for every experiment (nothing is changed)."""
    try:
        return jsonify({"ok": True, "rows": naming.preview(), "convention": naming.CONVENTION})
    except Exception as exc:  # noqa: BLE001
        return _fail(exc, trace=True)


@app.route("/api/names/apply", methods=["POST"])
def names_apply():
    try:
        return jsonify({"ok": True, **naming.apply(_json().get("experiment_ids") or None)})
    except Exception as exc:  # noqa: BLE001
        return _fail(exc, trace=True)


@app.route("/api/names/suggest", methods=["POST"])
def names_suggest():
    """Standard name and description for a plan that has not been run yet."""
    try:
        return jsonify({"ok": True, **naming.suggest(_json().get("spec") or {})})
    except Exception as exc:  # noqa: BLE001
        return _fail(exc, trace=True)


@app.route("/api/worksheet", methods=["POST"])
def worksheet_link():
    body = _json()
    ok = store.set_experiment_nexus(str(body.get("experiment_id", "")).strip(),
                                    str(body.get("worksheet_id", "")).strip())
    return jsonify({"ok": ok, "error": "" if ok else "Experiment id missing."})


@app.route("/api/experiment_meta", methods=["POST"])
def experiment_meta():
    body = _json()
    ok = store.set_experiment_meta(str(body.get("experiment_id", "")).strip(),
                                   body.get("n_reads"), body.get("interval_min"))
    return jsonify({"ok": ok})


# --------------------------------------------------------------------------- #
# 3. Analyze
# --------------------------------------------------------------------------- #
@app.route("/api/plot", methods=["POST"])
def plot():
    try:
        body = _json()
        image, err = store.render(body.get("experiment_id", ""), float(body.get("timepoint", 0)),
                                  float(body.get("threshold", 75)),
                                  title=str(body.get("title", "")).strip())
        return jsonify({"ok": err is None, "image": image, "error": err or ""})
    except Exception as exc:  # noqa: BLE001
        return _fail(exc, trace=True)


@app.route("/api/kinetics", methods=["POST"])
def kinetics():
    try:
        body = _json()
        experiment_id, threshold = str(body.get("experiment_id", "")).strip(), float(body.get("threshold", 75))
        image, err = store.kinetics(experiment_id, threshold, title=str(body.get("title", "")).strip())
        if err:
            return jsonify({"ok": False, "error": err})
        return jsonify({"ok": True, "image": image, "stats": store.kinetics_stats(experiment_id, threshold)})
    except Exception as exc:  # noqa: BLE001
        return _fail(exc, trace=True)


@app.route("/api/metrics", methods=["POST"])
def metrics():
    try:
        body = _json()
        experiment_id = str(body.get("experiment_id", "")).strip()
        threshold, cutoff = float(body.get("threshold", 75)), float(body.get("cutoff_min", 46))
        if experiment_id:
            result = store.phase_metrics(experiment_id, threshold, cutoff)
            if not result:
                return jsonify({"ok": False, "error": "No data for this experiment yet."})
            return jsonify({"ok": True, "metrics": result})
        return jsonify({"ok": True, "table": store.phase_metrics_table(threshold, cutoff),
                        "threshold": threshold, "cutoff_min": cutoff})
    except Exception as exc:  # noqa: BLE001
        return _fail(exc, trace=True)


@app.route("/api/factors", methods=["POST"])
def factors():
    """Factors that vary in the selected experiments (the choices for the map axes)."""
    try:
        ids = _json().get("experiment_ids") or []
        factors_, series_ = report.factor_choices(ids)
        return jsonify({"ok": True, "factors": factors_, "series": series_, "groups": report.GROUPS})
    except Exception as exc:  # noqa: BLE001
        return _fail(exc, trace=True)


def _run_report(body: dict) -> dict:
    when = body.get("when", "equilibrium")
    if when not in ("equilibrium", "last", "cutoff"):
        when = float(when)
    ratios = [float(r) for r in re.split(r"[,\s]+", str(body.get("ratios", "")).strip()) if r] or None
    return report.build_report(
        body.get("experiment_ids") or [], str(body.get("x") or "surfactant_pct"),
        str(body.get("y") or "polymer_pct"), float(body.get("threshold", 75)), when,
        float(body.get("cutoff_min", 46)), str(body.get("group_by") or "polymer"), ratios,
        str(body.get("title", "")), str(body.get("z") or ""), str(body.get("view") or "auto"))


@app.route("/api/report", methods=["POST"])
def build_report():
    """Maps (2D, plus 3D with a third variable), summary, ranking, dilution curves and kinetics."""
    try:
        return jsonify(_run_report(_json()))
    except Exception as exc:  # noqa: BLE001
        return _fail(exc, trace=True)


@app.route("/api/report/docx", methods=["POST"])
def report_docx():
    """Same selections as /api/report, returned as a Word document."""
    try:
        body = _json()
        result = _run_report(body)
        if not result.get("ok"):
            return jsonify(result), 400
        content = report.build_docx(result, str(body.get("title", "")).strip())
        return send_file(io.BytesIO(content), mimetype="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                         as_attachment=True, download_name="coacervation_phase_diagram_report.docx")
    except Exception as exc:  # noqa: BLE001
        return _fail(exc, 500)


@app.route("/api/compare", methods=["POST"])
def compare():
    try:
        body = _json()
        image, err = store.compare_equilibrium(body.get("experiment_ids") or [],
                                               float(body.get("threshold", 75)),
                                               title=str(body.get("title", "")).strip())
        return jsonify({"ok": err is None, "image": image, "error": err or ""})
    except Exception as exc:  # noqa: BLE001
        return _fail(exc, trace=True)


# --------------------------------------------------------------------------- #
# 4. Data, cloud storage, Nexus, modeling export
# --------------------------------------------------------------------------- #
@app.route("/api/export/modeling")
def export_modeling():
    """Tidy CSV (one row per well x timepoint) for Bayesian modeling."""
    try:
        ids = [i for i in request.args.get("ids", "").split(",") if i.strip()]
        table = data.modeling_export(ids or None, float(request.args.get("threshold", 75)))
        if table.empty:
            return jsonify({"ok": False, "error": "No measurements to export yet."}), 404
        return send_file(io.BytesIO(table.to_csv(index=False).encode("utf-8")), mimetype="text/csv",
                         as_attachment=True, download_name="phase_diagram_modeling_dataset.csv")
    except Exception as exc:  # noqa: BLE001
        return _fail(exc, 500)


@app.route("/api/nexus/status")
def nexus_status():
    return jsonify({"ok": True, **nexus.status()})


@app.route("/api/nexus/verify", methods=["POST"])
def nexus_verify():
    try:
        body = _json()
        experiment_id = str(body.get("experiment_id", "")).strip()
        ids = list(body.get("batch_ids") or [])
        worksheet = str(body.get("worksheet_id", "")).strip()
        if experiment_id:
            details = data.experiment_details(experiment_id)
            ids += list((details.get("stock_ids") or {}).values())
            worksheet = worksheet or details.get("worksheet_id", "")
        return jsonify(nexus.verify(ids, worksheet))
    except Exception as exc:  # noqa: BLE001
        return _fail(exc)


@app.route("/api/blob/status")
def blob_status():
    try:
        client = blob.AzureBlobClient()
        status = client.status()
        status["ok"] = True
        status["experiments"] = blob.list_phase_experiments(client) if status["configured"] else []
        return jsonify(status)
    except Exception as exc:  # noqa: BLE001
        return _fail(exc)


@app.route("/api/blob/upload", methods=["POST"])
def blob_upload():
    try:
        experiment_id = str(_json().get("experiment_id", "")).strip()
        if not experiment_id:
            return jsonify({"ok": False, "error": "Select an experiment to save."})
        row = {str(r["experiment_id"]): r for r in store.list_experiments()}.get(experiment_id)
        measurements = store.measurements_for_experiment(experiment_id)
        if row is None or measurements.empty:
            return jsonify({"ok": False, "error": "No local measurements found for that experiment."})
        meta = {"experiment_name": row.get("experiment_name", ""), "surfactant": row.get("surfactant", ""),
                "polymer": row.get("polymer", ""), "worksheet_id": row.get("nexus_worksheet_id", ""),
                "plan_id": data.plan_for_experiment(experiment_id)}
        result = blob.merge_and_upload_phase_experiment(experiment_id, measurements, meta=meta)
        result["experiments"] = blob.list_phase_experiments()
        return jsonify(result)
    except Exception as exc:  # noqa: BLE001
        return _fail(exc, trace=True)


@app.route("/api/blob/delete", methods=["POST"])
def blob_delete():
    try:
        result = blob.delete_phase_experiment(_json().get("experiment_id", ""))
        result["experiments"] = blob.list_phase_experiments()
        return jsonify(result)
    except Exception as exc:  # noqa: BLE001
        return _fail(exc)


@app.route("/api/blob/preview")
def blob_preview():
    try:
        client = blob.AzureBlobClient()
        if not client.configured:
            return jsonify({"ok": False, "error": "Azure Blob not configured."})
        rows = blob.download_phase_measurements(client)
        return jsonify({"ok": True, "columns": list(rows.columns), "total": int(len(rows)),
                        "rows": rows.head(25).where(pd.notna(rows), None).to_dict("records")})
    except Exception as exc:  # noqa: BLE001
        return _fail(exc)


@app.route("/api/blob/download")
def blob_download():
    try:
        client = blob.AzureBlobClient()
        if not client.configured:
            return jsonify({"ok": False, "error": "Azure Blob not configured."}), 503
        output = io.BytesIO()
        with pd.ExcelWriter(output, engine="openpyxl") as writer:
            blob.download_phase_measurements(client).to_excel(writer, index=False, sheet_name="Measurements")
            pd.DataFrame(blob.list_phase_experiments(client)).to_excel(writer, index=False, sheet_name="Experiments")
        output.seek(0)
        return send_file(output, mimetype=XLSX_MIME, as_attachment=True,
                         download_name="phase_diagram_cloud_data.xlsx")
    except Exception as exc:  # noqa: BLE001
        return _fail(exc, 500)


phase_access.install(app)  # first, so blocked requests never reach (or restore) storage
install_storage(app)


if __name__ == "__main__":
    try:
        from waitress import serve
        print("Coacervation Phase Diagrams (waitress) -> http://localhost:5003")
        serve(app, host="127.0.0.1", port=5003, threads=8)
    except ImportError:
        app.run(host="127.0.0.1", port=5003, debug=True)
