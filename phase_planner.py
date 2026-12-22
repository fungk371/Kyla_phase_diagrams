"""Phase-diagram experiment planner.

Turns experiment goals (target final concentration ranges) plus stock
concentrations and FIS/Nexus batch ids into the ``Volumes`` / ``Test Solutions``
workbook used by the robot method and by ``ingest_experiment.py``.

Maths (reverse-engineered from the lab template "20261116 Phase Diagram
template.xlsx", reproduced to < 1e-8 uL, and consistent with the 36 experiments
already stored in phase_diagrams.db):

    volume_i = c_final_i * V_total / c_stock_i      (one stock per axis level)
    SW1      = V_total - sum(all other volumes)
"""
from __future__ import annotations

import io
import math
import re

import numpy as np
from openpyxl import Workbook

ROW_LETTERS = "ABCDEFGH"
VOLUME_COLUMNS = ["SW1", "PS1", "PS2", "AS1", "AS2", "AS3", "ADD1"]
STOCK_LABELS = {"SW1": "Water", "PS1": "Polymer stock 1", "PS2": "Polymer stock 2",
                "AS1": "Surfactant stock 1", "AS2": "Surfactant stock 2",
                "AS3": "Surfactant stock 3", "ADD1": "Additive"}
# FIS/Nexus ids: batch/sample ids (B-20260929-01693, S-20260828-07042) or plain FIS numbers (21720260)
BATCH_ID_RE = re.compile(r"^([A-Z]{1,3}-\d{8}-\d{4,6}|\d{6,10})$")
WELLS_PER_PLATE = 96

DEFAULTS = {
    "experiment_name": "",
    "total_volume_uL": 250.0,
    "hardness_gpg": 7.0,
    "surf_name": "13/2 SLS/CAPB pH 5.5",
    "surf_min_pct": 0.14,
    "surf_max_pct": 5.0,
    "surf_levels": 16,
    "surf_spacing": "log",
    "surf_low_levels": None,      # default: first half of levels uses the dilute stock (AS1)
    "AS1_pct": 7.0,
    "AS2_pct": 15.0,
    "poly_name": "",
    "poly_min_pct": 0.004,
    "poly_max_pct": 0.1,
    "poly_levels": 12,
    "poly_spacing": "log",
    "poly_low_levels": None,      # default: first half of levels uses the dilute stock (PS1)
    "PS1_pct": 0.2,
    "PS2_pct": 0.25,
    "min_pipette_uL": 4.0,
    "target_min_uL": 5.0,         # smallest volume the dilute stock is sized for
    "target_max_uL": 100.0,       # largest volume the concentrated stock is sized for
    "overage_pct": 20.0,
    "poly_parent_pct": 1.2,
    "recipe_batch_g": 50.0,
}


def normalize_batch_id(value) -> str:
    return re.sub(r"\s+", "", str(value or "")).upper()


def _num(spec, key, minimum=None, allow_none=False):
    value = spec.get(key, DEFAULTS.get(key))
    if value in (None, ""):
        if allow_none:
            return None
        raise ValueError(f"'{key}' is required.")
    try:
        value = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"'{key}' must be a number.") from None
    if not math.isfinite(value):
        raise ValueError(f"'{key}' must be a finite number.")
    if minimum is not None and value < minimum:
        raise ValueError(f"'{key}' must be at least {minimum:g}.")
    return value


def _levels(lo: float, hi: float, n: int, spacing: str) -> np.ndarray:
    if n < 1:
        raise ValueError("Number of levels must be at least 1.")
    if n == 1:
        return np.array([lo])
    if hi <= lo:
        raise ValueError("Maximum concentration must be larger than the minimum.")
    if spacing == "linear":
        return np.linspace(lo, hi, n)
    if lo <= 0:
        raise ValueError("Log spacing needs a minimum concentration above 0.")
    return np.geomspace(lo, hi, n)


def _split(spec, key, n, stock_low, stock_high):
    """How many of the first levels use the dilute stock."""
    value = spec.get(key)
    value = n // 2 if value in (None, "") else int(value)
    if not 0 <= value <= n:
        raise ValueError(f"'{key}' must be between 0 and {n}.")
    if stock_high is None:
        value = n
    if stock_low is None:
        value = 0
    return value


def plan_phase(spec: dict) -> dict:
    """Calculate every well's volumes. Returns rows, warnings, errors and prep info."""
    spec = {**DEFAULTS, **{k: v for k, v in (spec or {}).items() if v is not None}}
    errors, warnings = [], []

    total = _num(spec, "total_volume_uL", 1)
    n_surf = int(_num(spec, "surf_levels", 1))
    n_poly = int(_num(spec, "poly_levels", 1))
    surf = _levels(_num(spec, "surf_min_pct", 0), _num(spec, "surf_max_pct", 0),
                   n_surf, spec["surf_spacing"])
    poly = _levels(_num(spec, "poly_min_pct", 0), _num(spec, "poly_max_pct", 0),
                   n_poly, spec["poly_spacing"])

    stocks = {}
    for key in ("PS1", "PS2", "AS1", "AS2"):
        value = _num(spec, f"{key}_pct", 0, allow_none=True)
        stocks[key] = value if value and value > 0 else None

    surf_low = _split(spec, "surf_low_levels", n_surf, stocks["AS1"], stocks["AS2"])
    poly_low = _split(spec, "poly_low_levels", n_poly, stocks["PS1"], stocks["PS2"])

    def stock_for(index, n_low, low_key, high_key):
        key = low_key if index < n_low else high_key
        if not stocks[key]:
            raise ValueError(f"{key} concentration is needed for level {index + 1}.")
        return key

    rows = []
    for pi, c_poly in enumerate(poly):
        pkey = stock_for(pi, poly_low, "PS1", "PS2")
        for si, c_surf in enumerate(surf):
            skey = stock_for(si, surf_low, "AS1", "AS2")
            vol = dict.fromkeys(VOLUME_COLUMNS, 0.0)
            vol[pkey] = c_poly * total / stocks[pkey]
            vol[skey] = c_surf * total / stocks[skey]
            vol["SW1"] = total - sum(v for k, v in vol.items() if k != "SW1")
            index = len(rows)
            col, row = divmod(index % WELLS_PER_PLATE, 8)
            rows.append({
                "plate": index // WELLS_PER_PLATE + 1,
                "well": f"{ROW_LETTERS[row]}{col + 1}",
                "surf_pct": float(c_surf), "poly_pct": float(c_poly),
                "surf_stock": skey, "poly_stock": pkey, **vol,
            })

    negative = [r for r in rows if r["SW1"] < -1e-9]
    if negative:
        errors.append(f"{len(negative)} well(s) need more than {total:g} uL of stock "
                      f"(water would be negative). Use more concentrated stocks.")
    small = sorted({round(r[k], 3) for r in rows for k in ("PS1", "PS2", "AS1", "AS2")
                    if 0 < r[k] < spec["min_pipette_uL"]})
    if small:
        warnings.append(f"Smallest stock volumes are below {spec['min_pipette_uL']:g} uL "
                        f"({', '.join(f'{v:g}' for v in small[:4])} ...). Use a more dilute "
                        "low stock or raise the minimum concentration.")

    target_min = _num(spec, "target_min_uL", 0.1)
    target_max = _num(spec, "target_max_uL", 1)
    suggestions = {
        "AS1_pct": round(surf[0] * total / target_min, 4),
        "PS1_pct": round(poly[0] * total / target_min, 4),
        "AS2_pct_min": round(surf[-1] * total / target_max, 4),
        "PS2_pct_min": round(poly[-1] * total / target_max, 4),
        "note": (f"Dilute stock sized so the first level is {target_min:g} uL; concentrated "
                 f"stock must be at least this strong to keep the last level <= {target_max:g} uL."),
    }
    for key, minimum in (("AS2", "AS2_pct_min"), ("PS2", "PS2_pct_min")):
        if stocks[key] and stocks[key] < suggestions[minimum]:
            warnings.append(f"{key} is {stocks[key]:g}% but at least "
                            f"{suggestions[minimum]:g}% keeps volumes <= {target_max:g} uL.")

    ids = {k: normalize_batch_id(spec.get(f"{k}_id")) for k in VOLUME_COLUMNS}
    used = {k for k in VOLUME_COLUMNS if k != "SW1" and any(r[k] > 0 for r in rows)}
    for key in sorted(used):
        if not ids[key]:
            warnings.append(f"{key} ({STOCK_LABELS[key]}) has no Batch ID. Paste the FIS/Nexus "
                            "batch so the stock is traceable.")
    for key, value in ids.items():
        if value and not BATCH_ID_RE.match(value):
            warnings.append(f"{key}: '{value}' does not look like a batch id (expected e.g. "
                            "B-20260929-01693 or an FIS number like 21720260).")
    seen = {}
    for key, value in ids.items():
        if value:
            seen.setdefault(value, []).append(key)
    for value, keys in seen.items():
        if len(keys) > 1 and set(keys) not in ({"PS1", "PS2"}, {"AS1", "AS2"}):
            warnings.append(f"{' and '.join(keys)} share the same Batch ID {value}.")

    totals = {k: sum(r[k] for r in rows) for k in VOLUME_COLUMNS}
    overage = 1 + _num(spec, "overage_pct", 0) / 100
    prep = {k: {"total_uL": round(v, 1), "with_overage_mL": round(v * overage / 1000, 2)}
            for k, v in totals.items() if v > 0}

    return {
        "rows": rows, "errors": errors, "warnings": warnings, "suggestions": suggestions,
        "stocks": stocks, "ids": ids, "surf_levels": surf.tolist(), "poly_levels": poly.tolist(),
        "surf_low_levels": surf_low, "poly_low_levels": poly_low,
        "n_wells": len(rows), "n_plates": math.ceil(len(rows) / WELLS_PER_PLATE),
        "total_volume_uL": total, "prep": prep, "recipes": stock_recipes(spec, stocks),
        "spec": spec,
    }


def dilution_recipe(parent_pct: float, target_pct: float, batch_g: float) -> dict:
    """Grams of parent solution + diluent for one stock (w/w, aqueous)."""
    if parent_pct <= 0 or target_pct <= 0:
        raise ValueError("Concentrations must be above 0.")
    if target_pct > parent_pct:
        raise ValueError(f"Target {target_pct:g}% is stronger than the parent {parent_pct:g}%.")
    parent_g = batch_g * target_pct / parent_pct
    return {"parent_g": round(parent_g, 3), "diluent_g": round(batch_g - parent_g, 3)}


def stock_recipes(spec: dict, stocks: dict) -> list[dict]:
    batch = _num(spec, "recipe_batch_g", 0.1)
    out = []
    parents = {"AS2": None, "AS1": stocks.get("AS2"),
               "PS1": spec.get("poly_parent_pct"), "PS2": spec.get("poly_parent_pct")}
    for key in ("AS2", "AS1", "PS1", "PS2"):
        target = stocks.get(key)
        if not target:
            continue
        parent = parents[key]
        entry = {"stock": key, "target_pct": target, "batch_g": batch}
        if parent in (None, ""):
            entry["note"] = "Use as supplied / neat blend (no dilution)."
        else:
            try:
                entry.update(dilution_recipe(float(parent), target, batch), parent_pct=float(parent))
            except ValueError as exc:
                entry["note"] = str(exc)
        out.append(entry)
    return out


def blend_recipe(components: list[dict], batch_g: float) -> dict:
    """Raw-material grams for a surfactant blend, e.g. 13% SLS + 2% CAPB actives."""
    lines, used = [], 0.0
    for comp in components:
        raw, target = float(comp["raw_active_pct"]), float(comp["target_active_pct"])
        if raw <= 0 or target <= 0:
            raise ValueError(f"{comp.get('name', 'Component')}: actives must be above 0.")
        grams = batch_g * target / raw
        used += grams
        lines.append({"name": comp.get("name", ""), "raw_g": round(grams, 3)})
    water = batch_g - used
    if water < 0:
        raise ValueError("The raw materials exceed the batch mass; use a larger batch or "
                         "more concentrated raw materials.")
    total_active = sum(float(c["target_active_pct"]) for c in components)
    return {"components": lines, "water_g": round(water, 3), "total_active_pct": total_active}


def design_csv(plan: dict) -> str:
    cols = ["plate", "well", "surf_pct", "poly_pct", *VOLUME_COLUMNS]
    out = [",".join(cols)]
    for r in plan["rows"]:
        out.append(",".join(str(r[c]) if isinstance(r[c], str) else f"{r[c]:.6g}" for c in cols))
    return "\n".join(out) + "\n"


def build_workbook(plan: dict) -> bytes:
    """Workbook with the exact two sheets of the lab template (the robot reads these)."""
    if plan["errors"]:
        raise ValueError(plan["errors"][0])
    spec = plan["spec"]
    wb = Workbook()
    ws = wb.active
    ws.title = "Volumes"
    ws.append(VOLUME_COLUMNS)
    for r in plan["rows"]:
        ws.append([r[c] for c in VOLUME_COLUMNS])

    sol = wb.create_sheet("Test Solutions")
    sol.append(["Solution", "Nexus_ID", "Description", "Concentration", "Units"])
    surf_desc = spec["surf_name"] or "Surfactant name"
    poly_desc = spec["poly_name"] or "Polymer name"
    stocks = plan["stocks"]
    entries = {
        "SW1": (f"water ({spec['hardness_gpg']:g} gpg)", spec["hardness_gpg"], "gpg"),
        "PS1": (poly_desc, stocks["PS1"], "%"), "PS2": (poly_desc, stocks["PS2"], "%"),
        "AS1": (surf_desc, stocks["AS1"], "%"), "AS2": (surf_desc, stocks["AS2"], "%"),
        "AS3": (None, None, None), "ADD1": (None, None, None),
    }
    for key in VOLUME_COLUMNS:
        desc, conc, units = entries[key]
        sol.append([key, plan["ids"].get(key) or None, desc, conc, units])
    for sheet in (ws, sol):
        for col in sheet.columns:
            sheet.column_dimensions[col[0].column_letter].width = 16
    sol.column_dimensions["B"].width = 22
    sol.column_dimensions["C"].width = 34
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
