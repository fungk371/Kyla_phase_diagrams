"""Ingest plate-reader reads for runs that have no design workbook (standard 16 x 12 grid).

Most runs use the default Hamilton design: 16 log-spaced surfactant levels (0.14-5 %) by 12 log-spaced polymer levels
(0.004-0.1 %) on two 96-well plates. When the Excel sheet that was run is not to hand, the final concentrations of every
well follow from that design, so the reads can still be stored and mapped. The order of the levels along the plate differs
between method versions, so it is detected from the data (a real phase map is smooth). Stock volumes and batch ids are NOT
known in this case (they stay empty); upload the original sheet later to replace them.

An optional co-surfactant is stored as a fixed share of the total surfactant (e.g. 75/25 = 25 % co-surfactant). The
surfactant axis is the primary surfactant (as in the 100/0 control); the co-surfactant follows from the share.
"""
from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

import phase_planner as planner

SOURCE_LABEL = "No sheet: standard 16 x 12 grid (0.14-5 % surfactant, 0.004-0.1 % polymer)"
GRID_FILE = "standard 16x12 grid (no volumes sheet)"
ABBREVIATIONS = {"rham": "Rhamnolipid", "rl": "Rhamnolipid", "trl": "Rhamnolipid"}
# 20260306 Rham_CAPB_75_25_AMT_7gpg  ->  Rham, CAPB, 75, 25, AMT, 7
_KEY_RE = re.compile(r"(?P<surf>[A-Za-z][A-Za-z0-9]*)_(?P<co>[A-Za-z][A-Za-z0-9]*)_(?P<a>\d+(?:\.\d+)?)_(?P<b>\d+(?:\.\d+)?)"
                     r"_(?P<poly>[A-Za-z][A-Za-z0-9\-]*)_(?P<gpg>\d+(?:\.\d+)?)\s*gpg", re.I)


def guess_from_key(key: str) -> dict:
    """Pre-fill the upload form from a name such as '20260306 Rham_CAPB_75_25_AMT_7gpg'."""
    found = _KEY_RE.search(str(key or ""))
    if not found:
        return {}
    a, b = float(found.group("a")), float(found.group("b"))
    surf = found.group("surf")
    total = a + b
    return {"surfactant": ABBREVIATIONS.get(surf.lower(), surf), "cosurfactant": found.group("co").upper(),
            "cosurf_share_pct": round(100.0 * b / total, 4) if total else 0.0,
            "polymer": found.group("poly"), "hardness_gpg": float(found.group("gpg"))}


def surfactant_label(surfactant: str, cosurfactant: str, share_pct: float, ph: str = "") -> str:
    """'75/25 Rhamnolipid/CAPB pH 7' (the blend naming convention: ratio first, then the components)."""
    parts = []
    if cosurfactant:
        main = 100.0 - float(share_pct)
        parts.append(f"{main:g}/{float(share_pct):g} {surfactant}/{cosurfactant}")
    else:
        parts.append(surfactant)
    if str(ph or "").strip():
        parts.append(f"pH {str(ph).strip()}")
    return " ".join(parts)


LAYOUTS = {
    # index counts wells down each plate column (A1, B1 ... H1, A2 ...), plate 1 then plate 2
    "surfactant_fastest": lambda idx: (idx % 16, idx // 16),   # default Hamilton design (phase_planner)
    "polymer_fastest": lambda idx: (idx // 12, idx % 12),      # older design: 12 polymer levels per surfactant level
}
LAYOUT_TEXT = {"surfactant_fastest": "surfactant level changes fastest along the plate (standard design)",
               "polymer_fastest": "polymer level changes fastest along the plate"}


def design(layout: str = "surfactant_fastest") -> pd.DataFrame:
    """plate, well, row, column, surfactant_pct, polymer_pct for the 192-well design in the given layout."""
    plan = planner.plan_phase({})
    surf, poly = plan["surf_levels"], plan["poly_levels"]
    rows = []
    for r in plan["rows"]:
        col, row_index = int(r["well"][1:]) - 1, planner.ROW_LETTERS.index(r["well"][0])
        s, p = LAYOUTS[layout]((r["plate"] - 1) * planner.WELLS_PER_PLATE + col * 8 + row_index)
        rows.append({"plate": r["plate"], "well": r["well"], "row": r["well"][0], "column": col + 1,
                     "surfactant_pct": float(surf[s]), "polymer_pct": float(poly[p])})
    return pd.DataFrame(rows)


def _roughness(frame: pd.DataFrame) -> float:
    """Mean jump in %T between neighbouring compositions; a real phase map is smooth, a wrongly ordered one is not."""
    grid = frame.pivot_table(index="polymer_pct", columns="surfactant_pct", values="transmission_pct")
    values = grid.to_numpy(float)
    return float(np.nanmean(np.abs(np.diff(values, axis=0))) + np.nanmean(np.abs(np.diff(values, axis=1))))


def detect_layout(reads: pd.DataFrame) -> str:
    """Pick the well ordering that makes the plate-average %T surface smoothest."""
    mean = reads.groupby(["plate", "well"], as_index=False)["transmission_pct"].mean()
    scores = {name: _roughness(mean.merge(design(name), on=["plate", "well"])) for name in LAYOUTS}
    return min(scores, key=scores.get)


def ingest_standard_grid(db_path, experiment_id: str, experiment_name: str, txt_folder, *, surfactant_label_text: str,
                         polymer: str, cosurfactant: str = "", cosurf_share_pct: float = 0.0,
                         hardness_gpg: float = 7.0, layout: str = "auto") -> dict:
    """Store every well x read of the plate-reader files in ``txt_folder``. Returns {"rows": n, "layout": name}."""
    from ingest_experiment import read_transmission_data

    share = float(cosurf_share_pct or 0.0)
    if not 0.0 <= share < 100.0:
        raise ValueError("Co-surfactant share must be between 0 and 100 %.")
    reads = read_transmission_data(txt_folder)
    reads = reads[reads["well"].astype(str).str.fullmatch(r"[A-H]\d{1,2}")].copy()
    reads["transmission_pct"] = pd.to_numeric(reads["transmission_pct"], errors="coerce")
    if layout == "auto":
        layout = detect_layout(reads.merge(design(), on=["plate", "well"], how="inner")[["plate", "well", "transmission_pct"]])
    data = reads.merge(design(layout), on=["plate", "well"], how="inner")
    if data.empty:
        raise ValueError("The plate-reader wells did not match the standard 96-well layout (A1-H12).")
    data["experiment_id"], data["experiment_name"] = experiment_id, experiment_name
    data["date_created"] = datetime.now().isoformat()
    data["surfactant_name"] = surfactant_label_text
    data["cosurfactant_name"] = cosurfactant or None
    data["polymer_name"] = polymer
    data["water_hardness_gpg"] = float(hardness_gpg)
    data["cosurfactant_pct"] = data["surfactant_pct"] * share / (100.0 - share) if cosurfactant else 0.0
    data["total_volume_uL"] = 250.0
    data["solution_concentrations_json"] = json.dumps({})
    data["excel_filename"] = f"{GRID_FILE}; {LAYOUT_TEXT[layout]}"
    columns = ["experiment_id", "experiment_name", "date_created", "plate", "well", "row", "column", "surfactant_name",
               "cosurfactant_name", "polymer_name", "water_hardness_gpg", "total_volume_uL",
               "solution_concentrations_json", "surfactant_pct", "cosurfactant_pct", "polymer_pct",
               "timepoint_minutes", "transmission_pct", "excel_filename", "transmission_filename"]
    conn = sqlite3.connect(str(Path(db_path)))
    try:
        conn.executemany("DELETE FROM measurements WHERE experiment_id = ? AND timepoint_minutes = ?",
                         [(experiment_id, float(t)) for t in data["timepoint_minutes"].unique()])
        conn.executemany(f"INSERT INTO measurements ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))})",
                         data[columns].astype(object).where(data[columns].notna(), None).values.tolist())
        conn.commit()
    finally:
        conn.close()
    return {"rows": len(data), "layout": layout}
