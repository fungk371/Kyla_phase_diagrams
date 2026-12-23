"""Link performance results (for example PTL wet friction) to an experimental set and compare them with coacervation.

The method owner uploads a CSV or Excel file with one row per polymer x surfactant pair (or per experiment)
and one numeric result column. For the matched experiments the site reports how well each of three things
lines up with the result (Spearman rank correlation and the share of the spread explained):
  - coacervation (share of wells precipitated)      -> hypothesis H2, coacervate deposition
  - polymer identity                                -> hypothesis H1, polymer adsorption
  - surfactant identity
Small sets give leads, not proof, and the page says so. State lives in phase_perf.json (private, persisted).
"""
from __future__ import annotations

import base64
import io
import re
from pathlib import Path

import numpy as np
import pandas as pd
from matplotlib.figure import Figure
from scipy.stats import spearmanr

import phase_data as data
import phase_report as report

PERF_PATH = Path("phase_perf.json")
OCEAN, NAVY = "#4F7C94", "#1F3A5F"


def _key(text) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(text or "").lower())


def _split_name(name: str) -> tuple[str, str]:
    surf, _, poly = str(name).rpartition(" x ")
    return surf, re.sub(r"\s*\(run \d+\)$", "", poly).strip()


def parse_file(content: bytes, filename: str, set_experiments: list[dict]) -> dict:
    """Read the upload, match rows to the set's experiments and return {metric, values, unmatched}."""
    frame = (pd.read_excel(io.BytesIO(content)) if filename.lower().endswith(("xlsx", "xlsm", "xls"))
             else pd.read_csv(io.BytesIO(content)))
    frame.columns = [str(c).strip() for c in frame.columns]
    lower = {c.lower(): c for c in frame.columns}
    id_col = next((lower[k] for k in ("experiment_id", "experiment", "experiment name", "name", "sample") if k in lower), None)
    pol_col = next((lower[k] for k in ("polymer",) if k in lower), None)
    sur_col = next((lower[k] for k in ("surfactant", "surfactant system", "chassis") if k in lower), None)
    keys = {c for c in (id_col, pol_col, sur_col) if c}
    numeric = [c for c in frame.columns if c not in keys and pd.to_numeric(frame[c], errors="coerce").notna().sum() >= 2]
    if not numeric:
        raise ValueError("Add a numeric result column (for example 'SACS wet friction').")
    if not id_col and not (pol_col and sur_col):
        raise ValueError("Each row needs an experiment name or both a polymer and a surfactant column.")
    metric = numeric[0]
    by_id = {_key(e["experiment_id"]): e["experiment_id"] for e in set_experiments}
    by_name = {_key(e.get("experiment_name")): e["experiment_id"] for e in set_experiments}
    by_pair: dict = {}
    for e in set_experiments:
        surf, poly = _split_name(e.get("experiment_name", ""))
        by_pair.setdefault((_key(surf), _key(poly)), []).append(e["experiment_id"])
    values: dict[str, list[float]] = {}
    unmatched = []
    for _, row in frame.iterrows():
        v = pd.to_numeric(row[metric], errors="coerce")
        if pd.isna(v):
            continue
        hits: list[str] = []
        if id_col:
            hit = by_id.get(_key(row[id_col])) or by_name.get(_key(row[id_col]))
            hits = [hit] if hit else []
        if not hits and pol_col and sur_col:
            hits = by_pair.get((_key(row[sur_col]), _key(row[pol_col])), [])
        if not hits:
            unmatched.append(" / ".join(str(row[c]) for c in (id_col, sur_col, pol_col) if c))
            continue
        for h in hits:
            values.setdefault(h, []).append(float(v))
    return {"metric": str(metric), "values": {k: float(np.mean(v)) for k, v in values.items()},
            "unmatched": unmatched, "source": filename}


def save(set_id: str, linked: dict) -> None:
    store = data._load(PERF_PATH)
    store[set_id] = linked
    data._save(PERF_PATH, store)


def load(set_id: str) -> dict:
    return data._load(PERF_PATH).get(set_id, {})


def remove(set_id: str) -> None:
    store = data._load(PERF_PATH)
    store.pop(set_id, None)
    data._save(PERF_PATH, store)


def _eta2(values: pd.Series, groups: pd.Series) -> float | None:
    if groups.nunique() < 2 or len(values) < 4:
        return None
    total = ((values - values.mean()) ** 2).sum()
    if total == 0:
        return None
    within = sum(((g - g.mean()) ** 2).sum() for _, g in values.groupby(groups))
    n, k = len(values), groups.nunique()
    if n <= k:
        return None
    # adjusted for the number of groups so that many small groups do not look like an effect
    return float(max(0.0, 1 - (within / (n - k)) / (total / (n - 1))))


def analyse(set_id: str, experiment_ids: list[str], threshold: float = report.DEFAULT_THRESHOLD) -> dict:
    linked = load(set_id)
    if not linked or not linked.get("values"):
        return {"ok": False, "error": "No performance results are linked to this set yet."}
    result = report.build_report(experiment_ids, threshold=threshold, group_by="polymer")
    if not result.get("ok"):
        return result
    rows = []
    for r in result["table"]:
        if r["experiment_id"] in linked["values"]:
            surf, poly = _split_name(r["name"])
            rows.append({"name": r["name"], "polymer": poly, "surfactant": surf or r["surfactant"],
                         "precipitated_pct": r["precipitated_pct"], "metric": linked["values"][r["experiment_id"]]})
    if len(rows) < 4:
        return {"ok": False, "error": f"Only {len(rows)} experiments have a result; at least 4 are needed to compare."}
    df = pd.DataFrame(rows)
    rho, p = spearmanr(df["precipitated_pct"], df["metric"])
    rho = None if np.isnan(rho) else float(rho)
    ranked = df["metric"].rank()
    eta_poly, eta_surf = _eta2(ranked, df["polymer"]), _eta2(ranked, df["surfactant"])
    n = len(df)
    strength = "lead only" if n < 8 else "suggestive" if n < 20 else "moderate evidence"
    metric = linked["metric"]

    def pct(v):
        return "n/a" if v is None else f"{100 * v:.0f}%"

    lines = [f"Coacervation (share of wells precipitated) vs {metric}: Spearman \u03c1 = {rho:+.2f} (n = {n})." if rho is not None
             else "Coacervation vs result could not be ranked.",
             f"Polymer identity explains {pct(eta_poly)} of the spread in {metric} ranks; surfactant identity explains {pct(eta_surf)}.",
             "If polymer explains much more than coacervation does, that points to H1 (polymer adsorption); if coacervation tracks "
             "the result, that points to H2 (coacervate deposition). Small sets give leads, not proof."]
    fig = Figure(figsize=(6.2, 4.6))
    ax = fig.subplots()
    polymers = sorted(df["polymer"].unique())
    palette = ["#4F7C94", "#C58B5A", "#6D9B7C", "#8C6BA8", "#B9697A", "#7C8A96", "#A8A04B"]
    for i, pol in enumerate(polymers):
        sub = df[df["polymer"] == pol]
        ax.scatter(sub["precipitated_pct"], sub["metric"], s=46, color=palette[i % len(palette)], label=pol, edgecolor="white", linewidth=0.6)
    for _, r in df.iterrows():
        ax.annotate(r["surfactant"], (r["precipitated_pct"], r["metric"]), fontsize=6.5, xytext=(3, 3), textcoords="offset points", color="#5a6775")
    ax.set_xlabel("Wells precipitated (%)  - coacervation", fontsize=9)
    ax.set_ylabel(metric, fontsize=9)
    ax.set_title(f"Coacervation vs {metric}", loc="left", fontsize=11, fontweight="bold", color=NAVY)
    ax.legend(fontsize=7, title="Polymer", title_fontsize=7.5, frameon=False)
    ax.grid(True, alpha=0.25)
    fig.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=105, facecolor="white", bbox_inches="tight")
    return {"ok": True, "metric": metric, "n": n, "rho": rho, "p": None if np.isnan(p) else float(p), "strength": strength,
            "eta_polymer": eta_poly, "eta_surfactant": eta_surf, "lines": lines, "rows": rows,
            "image": base64.b64encode(buf.getvalue()).decode("ascii"), "unmatched": linked.get("unmatched", []),
            "source": linked.get("source", "")}
