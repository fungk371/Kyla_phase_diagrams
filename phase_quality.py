"""Run quality, missing-detail checks and the archive flag for the phase-diagram site.

Run quality is a 0-100 score with plain-language reasons. It looks for wells that disagree sharply with
all of their neighbours on the plate (bubbles, short fills), unreadable wells, too few reads and a plate
average that never settles. A real phase boundary is a smooth edge, so only isolated spikes count.

Archived experiments (tests, failed runs) are hidden from the lists but never deleted. State lives in
phase_archive.json (private, persisted by BeautyFast storage like the other phase_*.json files).
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

import phase_data as data
import phase_report as report

ARCHIVE_PATH = Path("phase_archive.json")
TEST_WORDS = ("test", "trial", "practice", "dummy")
GOOD, FAIR = 80, 50


# ---- archive -------------------------------------------------------------- #
def archived() -> dict:
    return data._load(ARCHIVE_PATH)


def set_archived(experiment_ids: list[str], flag: bool, reason: str = "") -> dict:
    import datetime as dt

    store = archived()
    for eid in (str(e).strip() for e in experiment_ids):
        if not eid:
            continue
        if flag:
            store[eid] = {"reason": reason.strip(), "date": dt.date.today().isoformat()}
        else:
            store.pop(eid, None)
    data._save(ARCHIVE_PATH, store)
    return store


def looks_like_test(name: str, experiment_id: str = "") -> bool:
    text = f"{name} {experiment_id}".lower()
    return any(word in text.split() or f" {word}" in f" {text}" for word in TEST_WORDS)


# ---- missing details ------------------------------------------------------ #
def missing_details(row: dict) -> list[str]:
    """What a library row still lacks before it can be trusted in a report."""
    gaps = []
    if not str(row.get("ph") or "").strip():
        gaps.append("pH not recorded")
    if not str(row.get("water") or "").strip():
        gaps.append("water type not recorded")
    if not str(row.get("polymer") or "").strip() or str(row.get("polymer")).lower() == "none":
        gaps.append("polymer not identified")
    if not str(row.get("surfactant_label") or "").strip():
        gaps.append("surfactant not identified")
    if not row.get("has_stock_ids"):
        gaps.append("no stock batch IDs")
    if not row.get("nexus_worksheet_id"):
        gaps.append("no Nexus worksheet")
    return gaps


# ---- run quality ---------------------------------------------------------- #
def _outliers(sub: pd.DataFrame, xk: str, yk: str) -> int:
    """Wells that differ by >15 %T from each of their 4 nearest neighbours and >20 from their median."""
    pts = sub[[xk, yk, "transmission_pct"]].dropna()
    if len(pts) < 12:
        return 0
    xs = np.log10(pts[xk].clip(lower=1e-9).to_numpy())
    ys = np.log10(pts[yk].clip(lower=1e-9).to_numpy())
    xs = (xs - xs.min()) / max(np.ptp(xs), 1e-9)
    ys = (ys - ys.min()) / max(np.ptp(ys), 1e-9)
    t = pts["transmission_pct"].to_numpy()
    coords = np.column_stack([xs, ys])
    count = 0
    for i in range(len(t)):
        d = np.hypot(coords[:, 0] - coords[i, 0], coords[:, 1] - coords[i, 1])
        d[i] = np.inf
        near = np.argsort(d)[:4]
        diffs = np.abs(t[near] - t[i])
        if diffs.min() > 15 and abs(t[i] - np.median(t[near])) > 20:
            count += 1
    return count


def run_quality(df: pd.DataFrame, when="equilibrium", cutoff: float = report.DEFAULT_CUTOFF) -> dict:
    """Score one experiment's measurements (the frame from phase_report.load)."""
    if df.empty:
        return {"score": 0, "level": "red", "reasons": ["no measurements"], "outlier_wells": 0}
    kin = report.kinetics(df)
    tp = report.pick_time(kin["times"], when, kin["t95"], cutoff)
    sub = df[df["timepoint_minutes"] == tp]
    xk, yk = "surfactant_pct", "polymer_pct"
    score, reasons = 100.0, []
    n_out = _outliers(sub, xk, yk) if xk in sub and yk in sub else 0
    share = n_out / max(len(sub), 1)
    if n_out:
        score -= min(40.0, share * 200)
        reasons.append(f"{n_out} isolated well{'s' if n_out != 1 else ''} disagree with all neighbours (bubble or short fill?)")
    t = sub["transmission_pct"]
    bad = int(((t < 0) | (t > 110)).sum())
    if bad:
        score -= min(20.0, bad * 2)
        reasons.append(f"{bad} reading{'s' if bad != 1 else ''} outside 0-110 %T")
    if len(kin["times"]) < 3:
        score -= 15
        reasons.append(f"only {len(kin['times'])} read{'s' if len(kin['times']) != 1 else ''}, so the time course is thin")
    elif kin["t95"] is not None and kin["t95"] >= kin["times"][-1] and kin["avg"][-1] < 99:
        score -= 10
        reasons.append("plate average is still changing at the last read")
    if len(sub) < 90:
        score -= 10
        reasons.append(f"only {len(sub)} wells at the analysed read")
    score = int(max(0, round(score)))
    return {"score": score, "level": "green" if score >= GOOD else "amber" if score >= FAIR else "red",
            "reasons": reasons or ["no problems found"], "outlier_wells": n_out, "wells": int(len(sub)),
            "read_min": round(float(tp), 1)}


_CACHE: dict = {}


def score_all(rows: list[dict]) -> list[dict]:
    """Score every experiment (cached by id + point count) and merge with the missing-detail list."""
    out = []
    for row in rows:
        eid = str(row["experiment_id"])
        key = (eid, row.get("n_points"))
        if key not in _CACHE:
            _CACHE[key] = run_quality(report.load(eid))
        out.append({"experiment_id": eid, "name": row.get("experiment_name") or eid, "set_names": row.get("set_names", []),
                    "missing": missing_details(row), "archived": eid in archived(),
                    "suggest_archive": looks_like_test(row.get("experiment_name", ""), eid), **_CACHE[key]})
    return sorted(out, key=lambda r: (r["score"], r["name"]))
