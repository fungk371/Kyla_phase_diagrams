"""Plans, traceability links and the modeling export for the phase-diagram site.

Stores (JSON files beside phase_diagrams.db, persisted by phase_storage):
  phase_plans.json       saved experiment plans (goals + stocks + batch ids)
  phase_plan_links.json  experiment_id -> plan_id  (which plan produced the data)

The modeling export is one tidy row per well per timepoint with design variables
(final concentrations, volumes, stock concentrations + batch ids), the Nexus
worksheet and the measured %T - the input format for Bayesian modeling.
"""
from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

import phase_store as store

PLANS_PATH = Path("phase_plans.json")
PLAN_LINKS_PATH = Path("phase_plan_links.json")


def _load(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


# ---- plans ---------------------------------------------------------------- #
def save_plan(spec: dict, summary: dict, worksheet_id: str = "", notes: str = "",
              plan_id: str = "") -> dict:
    plans = _load(PLANS_PATH)
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    plan_id = plan_id.strip()
    if not plan_id:
        base = "PLAN-" + datetime.now().strftime("%Y%m%d-%H%M%S")
        plan_id, n = base, 1
        while plan_id in plans:  # plans saved in the same second must not overwrite each other
            n += 1
            plan_id = f"{base}-{n}"
    old = plans.get(plan_id, {})
    plans[plan_id] = {
        "plan_id": plan_id,
        "name": str(spec.get("experiment_name") or plan_id),
        "created": old.get("created", now), "updated": now,
        "worksheet_id": worksheet_id.strip(), "notes": notes.strip(),
        "status": old.get("status", "planned"),
        "spec": spec, "summary": summary,
    }
    _save(PLANS_PATH, plans)
    return plans[plan_id]


def list_plans() -> list[dict]:
    links = _load(PLAN_LINKS_PATH)
    by_plan: dict[str, list[str]] = {}
    for experiment_id, plan_id in links.items():
        by_plan.setdefault(plan_id, []).append(experiment_id)
    out = []
    for plan in _load(PLANS_PATH).values():
        out.append({**{k: plan.get(k, "") for k in
                       ("plan_id", "name", "created", "updated", "worksheet_id", "status")},
                    "summary": plan.get("summary", {}),
                    "experiments": by_plan.get(plan["plan_id"], [])})
    return sorted(out, key=lambda p: p["created"], reverse=True)


def get_plan(plan_id: str) -> dict | None:
    return _load(PLANS_PATH).get(plan_id)


def delete_plan(plan_id: str) -> bool:
    plans = _load(PLANS_PATH)
    if plans.pop(plan_id, None) is None:
        return False
    _save(PLANS_PATH, plans)
    return True


def mark_plan_status(plan_id: str, status: str) -> None:
    plans = _load(PLANS_PATH)
    if plan_id in plans:
        plans[plan_id]["status"] = status
        _save(PLANS_PATH, plans)


def link_plan(experiment_id: str, plan_id: str) -> None:
    links = _load(PLAN_LINKS_PATH)
    if plan_id:
        links[experiment_id] = plan_id
        mark_plan_status(plan_id, "data uploaded")
    else:
        links.pop(experiment_id, None)
    _save(PLAN_LINKS_PATH, links)


def plan_for_experiment(experiment_id: str) -> str:
    return _load(PLAN_LINKS_PATH).get(experiment_id, "")


# ---- per-experiment traceability ----------------------------------------- #
def _read(sql: str, params=()) -> pd.DataFrame:
    if not store.DB_PATH.exists():
        return pd.DataFrame()
    conn = sqlite3.connect(str(store.DB_PATH))
    try:
        return pd.read_sql_query(sql, conn, params=params)
    except Exception:  # noqa: BLE001
        return pd.DataFrame()
    finally:
        conn.close()


def stock_info(solution_json: str) -> dict:
    """Split the stored JSON into stock concentrations (%) and Nexus batch ids."""
    try:
        data = json.loads(solution_json or "{}")
    except ValueError:
        data = {}
    ids = data.pop("_nexus_ids", {}) if isinstance(data, dict) else {}
    ids = {k: re.sub(r"\.0$", "", str(v)) for k, v in ids.items()}  # repair ids stored as 21720383.0
    return {"conc_pct": data if isinstance(data, dict) else {}, "ids": ids}


def experiment_details(experiment_id: str) -> dict:
    df = _read("SELECT solution_concentrations_json, water_hardness_gpg, surfactant_name, "
               "cosurfactant_name, polymer_name, MIN(date_created) AS created, "
               "MAX(timepoint_minutes) AS last_read, COUNT(DISTINCT plate || well) AS wells "
               "FROM measurements WHERE experiment_id = ?", (experiment_id,))
    if df.empty or not df.iloc[0]["wells"]:
        return {}
    row = df.iloc[0]
    info = stock_info(row["solution_concentrations_json"])
    return {"experiment_id": experiment_id, "wells": int(row["wells"]),
            "hardness_gpg": row["water_hardness_gpg"], "surfactant": row["surfactant_name"],
            "cosurfactant": row["cosurfactant_name"], "polymer": row["polymer_name"],
            "created": row["created"], "last_read_min": row["last_read"],
            "stocks": info["conc_pct"], "stock_ids": info["ids"],
            "worksheet_id": store._load_nexus_links().get(experiment_id, ""),
            "plan_id": plan_for_experiment(experiment_id)}


# ---- modeling export ------------------------------------------------------ #
MODEL_COLUMNS = [
    "experiment_id", "experiment_name", "experiment_type", "ph", "water", "tags", "plan_id",
    "nexus_worksheet_id", "plate", "well",
    "surfactant_name", "polymer_name", "hardness_gpg", "surfactant_pct", "polymer_pct",
    "volume_SW1", "volume_PS1", "volume_PS2", "volume_AS1", "volume_AS2", "volume_AS3",
    "volume_ADD1", "total_volume_uL", "stock_AS1_pct", "stock_AS2_pct", "stock_PS1_pct",
    "stock_PS2_pct", "stock_AS1_batch", "stock_AS2_batch", "stock_PS1_batch",
    "stock_PS2_batch", "stock_SW1_batch", "timepoint_minutes", "transmission_pct",
    "absorbance", "precipitated",
]


def modeling_export(experiment_ids: list[str] | None = None, threshold: float = 75.0) -> pd.DataFrame:
    """Tidy table, one row per well x timepoint, ready for Bayesian modeling."""
    if experiment_ids:
        marks = ",".join("?" * len(experiment_ids))
        df = _read(f"SELECT * FROM measurements WHERE experiment_id IN ({marks})",
                   tuple(experiment_ids))
    else:
        df = _read("SELECT * FROM measurements")
    if df.empty:
        return pd.DataFrame(columns=MODEL_COLUMNS)
    links = store._load_nexus_links()
    plan_links = _load(PLAN_LINKS_PATH)
    df["plan_id"] = df["experiment_id"].map(plan_links).fillna("")
    df["nexus_worksheet_id"] = df["experiment_id"].map(links).fillna("")
    library = enrich_library([{"experiment_id": e, "experiment_name": g["experiment_name"].iloc[0],
                               "surfactant": g["surfactant_name"].iloc[0]} for e, g in df.groupby("experiment_id")])
    meta = {r["experiment_id"]: r for r in library}
    df["experiment_type"] = df["experiment_id"].map(lambda e: meta[e]["type"])
    df["ph"] = df["experiment_id"].map(lambda e: meta[e]["ph"])
    df["water"] = df["experiment_id"].map(lambda e: meta[e]["water"])
    df["tags"] = df["experiment_id"].map(lambda e: "; ".join(meta[e]["tags"]))
    df["hardness_gpg"] = df["water_hardness_gpg"]
    stocks = df["solution_concentrations_json"].map(stock_info)
    for key in ("AS1", "AS2", "PS1", "PS2"):
        df[f"stock_{key}_pct"] = stocks.map(lambda s, k=key: s["conc_pct"].get(k))
    for key in ("AS1", "AS2", "PS1", "PS2", "SW1"):
        df[f"stock_{key}_batch"] = stocks.map(lambda s, k=key: s["ids"].get(k, ""))
    pct = pd.to_numeric(df["transmission_pct"], errors="coerce")
    df["absorbance"] = np.where(pct > 0, 2 - np.log10(pct.where(pct > 0)), np.nan)
    df["precipitated"] = (pct < float(threshold)).astype("Int64").where(pct.notna())
    for col in MODEL_COLUMNS:
        if col not in df.columns:
            df[col] = None
    return df[MODEL_COLUMNS].sort_values(["experiment_id", "plate", "well", "timepoint_minutes"])


# ---- organization: experiment type, pH, water, tags ------------------------- #
TAGS_PATH = Path("phase_tags.json")
AUTO = "Auto-detect"
TYPE_SINGLE = "Single surfactant × polymer"
TYPE_BLEND = "Surfactant blend × polymer"
TYPE_COSURF = "Surfactant + co-surfactant × polymer"
TYPE_ADDITIVE = "Surfactant + additive (e.g. carbomer) × polymer"
TYPE_OTHER = "Other"
EXPERIMENT_TYPES = [TYPE_SINGLE, TYPE_BLEND, TYPE_COSURF, TYPE_ADDITIVE, TYPE_OTHER]

_PH_RE = re.compile(r"pH\s*([0-9]+(?:\.[0-9]+)?)", re.I)
_RATIO_LEAD_RE = re.compile(r"^\s*\d+(?:\.\d+)?(?:\s*[/:]\s*\d+(?:\.\d+)?)+\s*")


def parse_ph(*texts) -> str:
    for text in texts:
        found = _PH_RE.search(str(text or ""))
        if found:
            return found.group(1)
    return ""


def surfactant_components(label: str, cosurfactant: str = "") -> list[str]:
    """'13/2 SLS/CAPB pH 5.5' -> ['SLS', 'CAPB'];  'SLE3S pH 5.5' -> ['SLE3S']."""
    base = _PH_RE.sub("", str(label or ""))
    base = re.sub(r"\(.*?\)", "", base)
    base = _RATIO_LEAD_RE.sub("", base)
    parts = [p.strip() for p in re.split(r"[/+&,]|\band\b", base) if p.strip()]
    extra = [str(cosurfactant).strip()] if cosurfactant and str(cosurfactant).strip().lower() != "none" else []
    return parts + [c for c in extra if c not in parts] or ([str(label).strip()] if label else [])


def derive_type(components: list[str], cosurfactant: str = "") -> str:
    if cosurfactant and str(cosurfactant).strip().lower() not in ("", "none"):
        return TYPE_COSURF
    return TYPE_BLEND if len(components) > 1 else TYPE_SINGLE


def _date_of(experiment_id: str, created: str) -> str:
    found = re.match(r"^\s*(20\d{2})(\d{2})(\d{2})", str(experiment_id))
    return f"{found.group(1)}-{found.group(2)}-{found.group(3)}" if found else str(created or "")[:10]


def enrich_library(rows: list[dict]) -> list[dict]:
    """Add organization fields (type, surfactants, pH, water, tags, date ...) to experiment rows."""
    extra = _read(
        "SELECT experiment_id, MAX(water_hardness_gpg) AS hardness, MAX(cosurfactant_name) AS cosurf, "
        "MIN(date_created) AS created, COUNT(DISTINCT timepoint_minutes) AS n_timepoints, "
        "MAX(solution_concentrations_json) AS sj FROM measurements GROUP BY experiment_id")
    extra = extra.set_index("experiment_id").to_dict("index") if not extra.empty else {}
    overrides = _load(TAGS_PATH)
    for row in rows:
        eid = str(row["experiment_id"])
        x, ov = extra.get(eid, {}), overrides.get(eid, {})
        label = row.get("surfactant") or ""
        comps = surfactant_components(label, x.get("cosurf"))
        hardness = x.get("hardness")
        auto_type = derive_type(comps, x.get("cosurf"))
        row.update({
            "surfactant_label": label, "surfactants": comps,
            "type": ov.get("type") or auto_type, "type_auto": "type" not in ov,
            "ph": ov.get("ph") or parse_ph(label, row.get("experiment_name"), eid),
            "water": ov.get("water") or (f"{float(hardness):g} gpg" if hardness is not None and pd.notna(hardness) else ""),
            "tags": ov.get("tags", []), "date": _date_of(eid, x.get("created")),
            "n_timepoints": int(x.get("n_timepoints") or 0),
            "has_stock_ids": bool(stock_info(x.get("sj") or "")["ids"]),
        })
    return rows


def update_tags(experiment_ids: list[str], set_fields: dict | None = None,
                add_tags: list[str] | None = None, remove_tags: list[str] | None = None) -> int:
    """Edit type / pH / water / tags. An empty value for a field returns it to auto-detect."""
    data = _load(TAGS_PATH)
    for eid in experiment_ids:
        entry = data.setdefault(str(eid), {})
        for key in ("type", "ph", "water"):
            if set_fields and key in set_fields:
                value = str(set_fields[key] or "").strip()
                if value and value != AUTO:
                    entry[key] = value
                else:
                    entry.pop(key, None)
        tags = list(entry.get("tags", []))
        for tag in add_tags or []:
            tag = str(tag).strip()
            if tag and tag.lower() not in [t.lower() for t in tags]:
                tags.append(tag)
        drop = {str(t).strip().lower() for t in remove_tags or []}
        tags = [t for t in tags if t.lower() not in drop]
        if tags:
            entry["tags"] = tags
        else:
            entry.pop("tags", None)
        if not entry:
            data.pop(str(eid), None)
    _save(TAGS_PATH, data)
    return len(experiment_ids)


def split_tags(text) -> list[str]:
    return [t.strip() for t in re.split(r"[,;]", str(text or "")) if t.strip()]


def apply_plan_meta(experiment_id: str, spec: dict) -> None:
    """Carry a plan's experiment type / pH / water / tags onto its experiment."""
    fields = {k: spec.get(src) for k, src in (("type", "exp_type"), ("ph", "ph"), ("water", "water_label"))
              if spec.get(src) and spec.get(src) != AUTO}
    update_tags([experiment_id], fields, add_tags=split_tags(spec.get("tags")))
