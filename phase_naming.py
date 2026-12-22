"""Standard names and descriptions for phase-diagram experiments.

NAME         <surfactant system> x <polymer>
             single surfactant :  SLS x N3196
             surfactant blend  :  8/7/2 SLE3S SLS CAPB x JR30M   (ratio first, then the components, then x polymer)
DESCRIPTION  Run date | Surfactant (blend) | Polymer | pH | Water | reads | notes | previous name

The date is NOT put in the name; it goes in the description. Everything else that was studied (co-surfactant,
salt, additive ...) is spelled out in the description. If two experiments would get the same name, the later one
gets "(run 2)".
"""
from __future__ import annotations

import datetime as _dt
import re
from pathlib import Path

import pandas as pd

import phase_data as data
import phase_store as store

HISTORY_PATH = Path("phase_name_history.json")

SURFACTANT_ALIASES = {"SLESS": "SLE3S", "DSCG": "SCG", "RHAM": "Rhamnolipid", "RHAMNOLIPID": "Rhamnolipid"}
POLYMER_ALIASES = {"fenugreek 501": "Fenugreek"}
_RATIO = re.compile(r"^\s*(\d+(?:\.\d+)?(?:\s*[/:]\s*\d+(?:\.\d+)?)+)\s*")
_IGNORED_NOTE = re.compile(r"^\s*(?:pH\s*[\d.]+|\d+|\d+(?:\.\d+)?\s*gpg)\s*$", re.I)

CONVENTION = {
    "name": "<surfactant system> x <polymer>",
    "examples": ["SLS x N3196", "8/7/2 SLE3S SLS CAPB x JR30M"],
    "rules": [
        "Name = surfactant system, then x, then the polymer. Put a blend's ratio first: 8/7/2 SLE3S SLS CAPB x JR30M.",
        "Use short standard names (SLE3S, SCG, CAPB, KG30M ...). Do not put dates, pH, water or notes in the name.",
        "Description holds the details: run date, surfactant blend (8 SLE3S 7 SLS 2 CAPB), polymer, pH, water, "
        "anything else that was varied or unusual (co-surfactant, salt, additive, rerun, chassis).",
        "If two runs would share a name, the later one is called (run 2).",
    ],
}


def _canon_surfactant(token: str) -> str:
    key = token.strip().upper()
    return SURFACTANT_ALIASES.get(key, token.strip())


def _canon_polymer(name: str) -> str:
    name = re.sub(r"\s+", " ", str(name or "").strip())
    return POLYMER_ALIASES.get(name.lower(), name)


def parse_surfactant(label: str, cosurfactant: str = "") -> dict:
    """'8/7/2 SLE3S/SLS/CAPB pH 5.5' -> ratio [8, 7, 2], components ['SLE3S', 'SLS', 'CAPB']."""
    text = str(label or "")
    ratio_match = _RATIO.match(re.sub(r"pH\s*[\d.]+", "", text, flags=re.I))
    ratio = [float(x) for x in re.split(r"[/:]", ratio_match.group(1))] if ratio_match else []
    comps = [_canon_surfactant(c) for c in data.surfactant_components(text, cosurfactant)]
    if len(ratio) != len(comps):
        ratio = []
    return {"ratio": ratio, "components": comps}


def _num(x: float) -> str:
    return f"{x:g}"


def standard_name(surfactant_label: str, polymer: str, cosurfactant: str = "") -> str:
    s = parse_surfactant(surfactant_label, cosurfactant)
    system = " ".join(s["components"])
    if s["ratio"]:
        system = "/".join(_num(r) for r in s["ratio"]) + " " + system
    return f"{system} x {_canon_polymer(polymer)}".strip()


def _notes(old_name: str) -> list[str]:
    notes = [n.strip() for n in re.findall(r"\(([^)]*)\)", str(old_name or "")) if n.strip() and not _IGNORED_NOTE.match(n)]
    return notes


def describe(*, surfactant_label: str, polymer: str, cosurfactant: str = "", date: str = "", date_known: bool = True,
             ph: str = "", hardness=None, reads: int = 0, last_read_min=None, old_name: str = "",
             extra: list[str] | None = None, carry: list[str] | None = None) -> str:
    """``carry`` = Notes / Previous name / entered-as segments kept from an earlier description (re-running is safe)."""
    s = parse_surfactant(surfactant_label, cosurfactant)
    parts = []
    parts.append(f"Run date: {date}" if date and date_known else (f"Uploaded: {date} (run date not recorded)" if date else ""))
    comps = s["components"]
    if len(comps) > 1:
        if s["ratio"]:
            parts.append("Surfactant blend: " + " ".join(f"{_num(r)} {c}" for r, c in zip(s["ratio"], comps)))
        else:
            parts.append("Surfactant blend: " + " ".join(comps))
    else:
        parts.append(f"Single surfactant: {comps[0]}" if comps else "")
    poly = _canon_polymer(polymer)
    raw_poly = re.sub(r"\s+", " ", str(polymer or "").strip())
    parts.append(f"Polymer: {poly}" + (f" (entered as {raw_poly})" if raw_poly and raw_poly != poly else ""))
    parts.append(f"pH {ph}" if ph else "pH not recorded")
    parts.append(f"Water: {_num(float(hardness))} gpg" if hardness is not None and pd.notna(hardness) else "")
    if reads:
        parts.append(f"{reads} reads" + (f" to {_num(round(float(last_read_min), 1))} min" if last_read_min else ""))
    if carry is not None:
        parts.extend(carry)
        return " | ".join(p for p in parts if p)
    renamed = [c for c, raw in zip(comps, data.surfactant_components(surfactant_label, cosurfactant)) if c != raw]
    if renamed:
        parts.append("Surfactant entered as " + re.sub(r"\s+", " ", str(surfactant_label).strip()))
    notes = _notes(old_name) + list(extra or [])
    if notes:
        parts.append("Notes: " + "; ".join(notes))
    if old_name:
        parts.append(f"Previous name: {old_name}")
    return " | ".join(p for p in parts if p)


def _rows() -> list[dict]:
    rows = data.enrich_library(store.list_experiments())
    meta_extra = data._read(
        "SELECT experiment_id, MAX(cosurfactant_name) AS cosurf, MAX(water_hardness_gpg) AS hardness, "
        "MIN(date_created) AS created, MAX(timepoint_minutes) AS last_read, "
        "COUNT(DISTINCT timepoint_minutes) AS reads FROM measurements GROUP BY experiment_id")
    extra = {r["experiment_id"]: r for r in meta_extra.to_dict("records")}
    for row in rows:
        row.update({k: v for k, v in extra.get(str(row["experiment_id"]), {}).items() if k != "experiment_id"})
    return rows


_CARRIED = ("Surfactant entered as", "Notes:", "Previous name:")


def preview() -> list[dict]:
    """Old name -> standard name and description for every experiment (nothing is changed)."""
    out = []
    for row in _rows():
        eid = str(row["experiment_id"])
        dated = re.match(r"^\s*(20\d{2})(\d{2})(\d{2})", eid)
        date = f"{dated.group(1)}-{dated.group(2)}-{dated.group(3)}" if dated else str(row.get("created") or "")[:10]
        cosurf = row.get("cosurf") if str(row.get("cosurf") or "").lower() not in ("", "none", "nan") else ""
        old = str(row.get("experiment_name") or "")
        current = str(row.get("description") or "")
        standard = standard_name(row.get("surfactant_label") or row.get("surfactant"), row.get("polymer"), cosurf)
        # Already standardised: keep the notes / previous name from the stored description.
        carry = [s for s in current.split(" | ") if s.startswith(_CARRIED)] if current.startswith(("Run date:", "Uploaded:")) else None
        out.append({
            "experiment_id": eid, "old_name": old, "date": date, "current_description": current,
            "ph": str(row.get("ph") or ""), "name": standard,
            "description": describe(
                surfactant_label=row.get("surfactant_label") or row.get("surfactant") or "", polymer=row.get("polymer") or "",
                cosurfactant=cosurf, date=date, date_known=bool(dated), ph=str(row.get("ph") or ""),
                hardness=row.get("hardness"), reads=int(row.get("reads") or 0), last_read_min=row.get("last_read"),
                old_name=old if old and old != eid else "", carry=carry)})
    out.sort(key=lambda r: (r["date"], r["experiment_id"]))
    seen: dict[str, int] = {}
    for r in out:
        base = re.sub(r" \(run \d+\)$", "", r["name"])
        seen[base] = seen.get(base, 0) + 1
        if seen[base] > 1:
            r["name"] = f"{base} (run {seen[base]})"
    for r in out:
        r["changed"] = r["name"] != r["old_name"] or r["description"] != r["current_description"]
    return out


def apply(experiment_ids: list[str] | None = None) -> dict:
    """Write the standard names and descriptions; the old names are kept in phase_name_history.json."""
    wanted = {str(e) for e in experiment_ids} if experiment_ids else None
    history = data._load(HISTORY_PATH)
    done = 0
    for r in preview():
        if wanted is not None and r["experiment_id"] not in wanted:
            continue
        if r["old_name"] and r["old_name"] != r["name"]:
            history.setdefault(r["experiment_id"], []).append(r["old_name"])
        if r["ph"]:  # the pH may only be written in the old name, so keep it as an explicit value before renaming
            data.update_tags([r["experiment_id"]], {"ph": r["ph"]})
        store.rename_experiment(r["experiment_id"], r["name"])
        store.set_experiment_description(r["experiment_id"], r["description"])
        done += 1
    data._save(HISTORY_PATH, history)
    return {"applied": done}


def suggest(spec: dict) -> dict:
    """Name and description for a plan that has not been run yet (used by the Plan tab)."""
    surf = str(spec.get("surf_name") or "")
    poly = str(spec.get("poly_name") or "")
    ph = str(spec.get("ph") or "") or data.parse_ph(surf, spec.get("experiment_name"))
    hardness = spec.get("hardness_gpg")
    try:
        hardness = float(hardness) if str(hardness).strip() != "" else None
    except (TypeError, ValueError):
        hardness = None
    return {"name": standard_name(surf, poly),
            "description": describe(surfactant_label=surf, polymer=poly, date=_dt.date.today().isoformat(),
                                    date_known=True, ph=ph, hardness=hardness,
                                    extra=([str(spec.get("tags"))] if spec.get("tags") else None))}
