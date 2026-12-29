"""Experimental sets: group the runs that answer one question, and close a set out with a report package.

A set has a purpose, objective and notes, a Nexus worksheet ID and the experiments that belong to it. An
experiment can sit in more than one set. Closing a set out builds one zip (Word report, Excel workbook, plots,
full modeling CSV) to attach to the Nexus worksheet.

State lives in phase_sets.json (private, kept in BeautyFast storage like the other phase_*.json files).
"""
from __future__ import annotations

import base64
import datetime as dt
import io
import re
import uuid
import zipfile
from pathlib import Path

import pandas as pd

import phase_data as data
import phase_report as report

SETS_PATH = Path("phase_sets.json")
EDITABLE = ("name", "purpose", "objective", "notes", "outcome", "worksheet_id", "contacts")

PHASE1_RUNS = [
    "20261009 KG30M + SCG", "20261012 JR30M + SCG 2", "20261009 N3196 + SCG",
    "20261009 NatCaready + SCG 1", "20261012 Fenugreek 501 + SCG",
    "20261015 JR30M + AOS", "20261015 KG30M+ AOS (1)", "20261015 N3196 + AOS",
    "20261015 NatCaready+ AOS", "20261021 Fenugreek + aos (1)",
    "20261012 Fenugreek + SLE3S 1", "20261012 JR30M + SLE3S 1", "20261014 KG30M+ SLE3S",
    "20261014 N3196 + SLE3S", "20261014 NatCaready + SLE3S",
    "20261006 Fenugreek 501+SLS", "20261007 JR30M + SLS", "ph_kg30m_sls",
    "20261007 N3196 + SLS", "20261007 NatCaready + SLS",
]
EARLIER_RUNS = ["20260923 JR30M SLESS", "20260929 N3196 SLS", "20260930 NatCaready SLS",
                "20261001 N3196 SLE3S", "20261001 NatCaready SLES"]


def _defaults(ids: set[str]) -> dict:
    """First-time sets built from the experiments that exist (the Phase 1 set is the main one)."""
    screen = sorted(i for i in ids if i.startswith("ph_"))
    blends = sorted(i for i in ids if re.match(r"2026111[78] ", i))
    sets = [
        {"id": "phase1-single-surfactant", "name": "Phase 1: single surfactant x polymer (20 pairs)",
         "purpose": "Role of Coacervates in Wet Conditioning (Phase 1, for Sumanth)",
         "objective": "Map where coacervation forms for 20 single-surfactant x polymer pairs (JR30M, KG30M, N3196, "
                      "NatCaready and Fenugreek in SCG, AOS, SLE3S and SLS) at pH 5.5 and 7 gpg water, so Phase 2 can test "
                      "whether polymer identity or the amount of coacervate drives wet-friction reduction (PTL wet friction).",
         "notes": "One Hamilton STAR plate per pair; %T at 600 nm read over time on the plate reader. Reruns that were "
                  "replaced by a better run are kept in the set 'Earlier runs'.",
         "outcome": "", "worksheet_id": "", "run_ids": [i for i in PHASE1_RUNS if i in ids]},
        {"id": "single-surfactant-screen", "name": "Single-surfactant x polymer screen (technical report)",
         "purpose": "Screen which polymer-surfactant pairs coacervate",
         "objective": "AMT, DADMAC, Excel and KG30M in SCG, SLE3S and SLS at pH 5.5, plus rhamnolipid at pH 7 (7 gpg).",
         "notes": "", "outcome": "", "worksheet_id": "", "run_ids": screen},
        {"id": "blend-surfactant-polymer", "name": "Surfactant blends x polymer (Nov 2026)",
         "purpose": "Test whether surfactant blends change coacervation",
         "objective": "13/2 SLS CAPB and 8/7/2 SLE3S SLS CAPB blends with N3196, NatCaready, Fenugreek and JR30M at pH 5.5, 7 gpg.",
         "notes": "", "outcome": "", "worksheet_id": "", "run_ids": blends},
        {"id": "earlier-runs", "name": "Earlier runs (replaced by repeat runs)",
         "purpose": "Keep the first attempts for reference",
         "objective": "These runs were repeated; the repeats are in the Phase 1 set.",
         "notes": "", "outcome": "", "worksheet_id": "", "run_ids": [i for i in EARLIER_RUNS if i in ids]},
    ]
    now = dt.datetime.now().isoformat(timespec="seconds")
    return {s["id"]: {**s, "status": "open", "created": now, "closed_at": ""} for s in sets if s["run_ids"]}


def load_all(known_ids: set[str] | None = None) -> dict:
    sets = data._load(SETS_PATH)
    if not sets and not SETS_PATH.exists() and known_ids:
        sets = _defaults(known_ids)
        data._save(SETS_PATH, sets)
    return sets


def list_sets(known_ids: set[str] | None = None) -> list[dict]:
    sets = load_all(known_ids)
    out = []
    for s in sets.values():
        known = known_ids if known_ids is not None else set(s["run_ids"])
        out.append({**s, "n_runs": sum(1 for r in s["run_ids"] if r in known)})
    return sorted(out, key=lambda s: s["status"] == "closed")


def sets_by_experiment(known_ids: set[str] | None = None) -> dict[str, list[dict]]:
    mapping: dict[str, list[dict]] = {}
    for s in load_all(known_ids).values():
        for run in s["run_ids"]:
            mapping.setdefault(run, []).append({"id": s["id"], "name": s["name"]})
    return mapping


def _clean(fields: dict) -> dict:
    return {k: str(fields.get(k) or "").strip() for k in EDITABLE if k in fields}


def save_set(fields: dict, set_id: str = "") -> dict:
    sets = data._load(SETS_PATH)
    clean = _clean(fields)
    if set_id:
        if set_id not in sets:
            raise ValueError("That set no longer exists.")
        if "name" in clean and not clean["name"]:
            raise ValueError("A set needs a name.")
        sets[set_id].update(clean)
    else:
        if not clean.get("name"):
            raise ValueError("Give the set a name.")
        set_id = re.sub(r"[^a-z0-9]+", "-", clean["name"].lower()).strip("-")[:40] or "set"
        while set_id in sets:
            set_id = f"{set_id[:32]}-{uuid.uuid4().hex[:4]}"
        sets[set_id] = {"id": set_id, "name": "", "purpose": "", "objective": "", "notes": "", "outcome": "",
                        "worksheet_id": "", "contacts": "", "run_ids": [], "status": "open",
                        "created": dt.datetime.now().isoformat(timespec="seconds"), "closed_at": "", **clean}
    if "run_ids" in fields:
        sets[set_id]["run_ids"] = list(dict.fromkeys(str(r) for r in fields["run_ids"] if str(r).strip()))
    data._save(SETS_PATH, sets)
    return sets[set_id]


def add_runs(set_id: str, run_ids: list[str], remove: bool = False) -> dict:
    sets = data._load(SETS_PATH)
    if set_id not in sets:
        raise ValueError("That set no longer exists.")
    current = list(sets[set_id]["run_ids"])
    wanted = list(dict.fromkeys(str(r) for r in run_ids if str(r).strip()))
    current = [r for r in current if r not in wanted] if remove else current + [r for r in wanted if r not in current]
    sets[set_id]["run_ids"] = current
    data._save(SETS_PATH, sets)
    return sets[set_id]


def delete_set(set_id: str) -> bool:
    sets = data._load(SETS_PATH)
    if set_id not in sets:
        return False
    del sets[set_id]
    data._save(SETS_PATH, sets)
    return True


def set_status(set_id: str, closed: bool) -> dict:
    sets = data._load(SETS_PATH)
    if set_id not in sets:
        raise ValueError("That set no longer exists.")
    sets[set_id]["status"] = "closed" if closed else "open"
    sets[set_id]["closed_at"] = dt.date.today().isoformat() if closed else ""
    data._save(SETS_PATH, sets)
    return sets[set_id]


# --------------------------------------------------------------------------- #
# close-out package
# --------------------------------------------------------------------------- #
def file_stem(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", name).strip("_")[:60] or "experimental_set"


def intro_fields(s: dict, n_runs: int) -> list[tuple[str, str]]:
    pairs = [("Experimental set", s["name"]), ("Purpose", s.get("purpose", "")), ("Objective", s.get("objective", "")),
             ("Notes", s.get("notes", "")), ("Outcome", s.get("outcome", "")), ("Key contacts", s.get("contacts", "")),
             ("Nexus worksheet", s.get("worksheet_id", "")), ("Experiments", str(n_runs)),
             ("Status", "Closed " + s["closed_at"] if s.get("status") == "closed" and s.get("closed_at") else s.get("status", "open").capitalize())]
    return [(k, v) for k, v in pairs if v]


def _wells_at_read(table: list[dict]) -> pd.DataFrame:
    frames = []
    for row in table:
        df = report.load(row["experiment_id"])
        if df.empty:
            continue
        sub = df[(df["timepoint_minutes"] - row["read_min"]).abs() < 0.06]
        keep = [c for c in ("plate", "well", "surfactant_pct", "polymer_pct", "cosurfactant_pct", "additive_pct",
                            "water_hardness_gpg", "ph", "timepoint_minutes", "transmission_pct") if c in sub]
        out = sub[keep].copy()
        out.insert(0, "experiment", row["name"])
        out["precipitated"] = (out["transmission_pct"] < 75).astype(int)
        frames.append(out)
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def build_workbook(s: dict, rows: list[dict], result: dict, threshold: float) -> bytes:
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    about = pd.DataFrame(intro_fields(s, len(rows)), columns=["Item", "Detail"])
    ranking = pd.DataFrame(result.get("table", []))
    if not ranking.empty:
        cols = ["rank", "name", "surfactant", "polymer", "ph", "water", "read_min", "t95", "precipitated_pct",
                "strength", "mean_t", "n_wells", "response", "kinetic_class", "quality", "experiment_id"]
        ranking = ranking[[c for c in cols if c in ranking]].rename(columns={
            "rank": "Rank", "name": "Experiment", "surfactant": "Surfactant", "polymer": "Polymer", "ph": "pH",
            "water": "Water", "read_min": "Analysed read (min)", "t95": "t95 (min)", "precipitated_pct": "Precipitated wells (%)",
            "strength": "Strength", "mean_t": "Mean %T", "n_wells": "Wells", "response": "Response",
            "kinetic_class": "Kinetics", "quality": "Run quality (0-100)", "experiment_id": "Experiment ID"})
    runs = pd.DataFrame([{
        "Experiment": r.get("experiment_name") or r["experiment_id"], "Experiment ID": r["experiment_id"],
        "Description": r.get("description", ""), "Type": r.get("type", ""), "Surfactant": r.get("surfactant_label", ""),
        "Polymer": r.get("polymer", ""), "pH": r.get("ph", ""), "Water": r.get("water", ""), "Run date": r.get("date", ""),
        "Reads": r.get("n_timepoints", ""), "Data points": r.get("n_points", ""), "Plan": r.get("plan_id", ""),
        "Nexus worksheet": r.get("nexus_worksheet_id", ""), "Tags": "; ".join(r.get("tags") or [])} for r in rows])
    wells = _wells_at_read(result.get("table", []))
    notes = pd.DataFrame({"Notes": result.get("notes", []) + [
        f"A well is precipitated when %T is below {threshold:g}.",
        "The wells sheet shows each experiment at its analysed read; the CSV in the package has every read."]})

    settings = pd.DataFrame(result.get("settings", []), columns=["Setting", "Value"])
    linked = result.get("performance") or {}
    perf_sheet = pd.DataFrame(linked.get("rows", []))
    if not perf_sheet.empty:
        perf_sheet = perf_sheet.rename(columns={"name": "Experiment", "polymer": "Polymer", "surfactant": "Surfactant",
                                                "precipitated_pct": "Precipitated wells (%)", "metric": linked.get("metric", "Result")})

    buffer = io.BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        for name, frame in (("About this set", about), ("Ranking", ranking), ("Experiments", runs),
                            ("Wells at analysed read", wells), ("Performance link", perf_sheet),
                            ("Settings", settings), ("Notes", notes)):
            if frame.empty:
                continue
            frame.to_excel(writer, sheet_name=name, index=False)
            sheet = writer.sheets[name]
            sheet.freeze_panes = "A2"
            for cell in sheet[1]:
                cell.font = Font(bold=True, color="FFFFFF")
                cell.fill = PatternFill("solid", fgColor="4F7C94")
            for idx, col in enumerate(frame.columns, 1):
                width = max([len(str(col))] + [len(str(v)) for v in frame[col].head(200)]) + 2
                sheet.column_dimensions[get_column_letter(idx)].width = min(width, 70)
            if name in ("About this set", "Notes"):
                for row in sheet.iter_rows(min_row=2):
                    for cell in row:
                        cell.alignment = Alignment(wrap_text=True, vertical="top")
    return buffer.getvalue()


def build_package(s: dict, rows: list[dict], x: str = "surfactant_pct", y: str = "polymer_pct",
                  threshold: float = 75.0, when="equilibrium", cutoff: float = 46.0,
                  group_by: str = "polymer", perf_result: dict | None = None) -> tuple[bytes, dict]:
    """Zip for the Nexus worksheet. Returns (zip bytes, report result). Raises ValueError if there is no data."""
    ids = [r["experiment_id"] for r in rows]
    if not ids:
        raise ValueError("This set has no experiments yet.")
    result = report.build_report(ids, x, y, threshold, when, cutoff, group_by, None, s["name"])
    if not result.get("ok"):
        raise ValueError(result.get("error") or "Could not build the report.")
    if perf_result and perf_result.get("ok"):
        result["performance"] = perf_result
    if not s.get("worksheet_id"):
        result.setdefault("notes", []).append("No Nexus worksheet is linked to this set yet: add its WS- number before attaching this package.")
    stem = file_stem(s["name"])
    intro = intro_fields(s, len(ids))
    docx_bytes = report.build_docx(result, s["name"], intro=intro)
    workbook = build_workbook(s, rows, result, threshold)
    modeling = data.modeling_export(ids, threshold).to_csv(index=False).encode("utf-8")
    readme = (
        f"{s['name']}\nClose-out package built {dt.date.today().isoformat()}\n\n"
        f"Purpose:   {s.get('purpose', '')}\nObjective: {s.get('objective', '')}\n"
        f"Nexus worksheet: {s.get('worksheet_id') or '(not linked yet)'}\n\n"
        "Files\n"
        f"  {stem}_report.docx         Word report: summary, phase maps, ranking, dilution curves, kinetics\n"
        f"  {stem}_data.xlsx           Excel: set details, ranking, experiment list, wells at the analysed read\n"
        f"  {stem}_all_reads.csv       Every well x read, ready for modeling\n"
        "  plots\\                     The figures as PNG files\n\n"
        "Attach these files to the Nexus worksheet for this set.\n"
        "Method: automated high-throughput Hamilton STAR liquid handler, %T at 600 nm on the plate reader.\n")
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(f"{stem}_report.docx", docx_bytes)
        z.writestr(f"{stem}_data.xlsx", workbook)
        z.writestr(f"{stem}_all_reads.csv", modeling)
        for key, label in (("map_image", "phase_maps"), ("curves_image", "dilution_curves"), ("kinetics_image", "kinetics")):
            if result.get(key):
                z.writestr(f"plots/{stem}_{label}.png", base64.b64decode(result[key]))
        z.writestr("README.txt", readme)
    return out.getvalue(), result
