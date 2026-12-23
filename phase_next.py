"""What to run next (beta): suggestions that get better as more plates are run.

Two kinds of advice, both explained in plain language on the page:

1. Inside one phase map - where is the clear/turbid boundary least well pinned down?
   Every candidate composition on a fine grid is scored by (how close the interpolated %T is to the
   threshold) x (how far it is from any measured well) + a bonus where neighbouring wells disagree.
   The top picks are spread apart, and the boundary band gives a suggested zoomed range for a
   follow-up plate. As wells are added, the distance term shrinks, so the same map needs fewer new
   wells and the band narrows.

2. Across a set of polymer x surfactant pairs - which pair behaves unlike the rest?
   An additive model (polymer effect + surfactant effect) is fitted to the share of wells precipitated.
   Pairs the model gets most wrong are candidates for repeats or a closer look (a polymer that
   coacervates only with some surfactants is exactly what separates the two hypotheses), and missing
   pairs in the polymer x surfactant grid are predicted with an error bar from leave-one-out checks.
   More pairs -> a smaller leave-one-out error and a more trustworthy prediction.
"""
from __future__ import annotations

import re

import numpy as np
import pandas as pd
from scipy.interpolate import griddata

import phase_report as report

GRID, MIN_SEPARATION, N_PICKS = 45, 0.14, 6


def _norm(sub: pd.DataFrame, xk: str, yk: str):
    pts = sub[[xk, yk, "transmission_pct"]].dropna()
    pts = pts[(pts[xk] > 0) & (pts[yk] > 0)]
    if len(pts) < 12:
        return None
    lx, ly = np.log10(pts[xk].to_numpy()), np.log10(pts[yk].to_numpy())
    box = (lx.min(), np.ptp(lx) or 1e-9, ly.min(), np.ptp(ly) or 1e-9)
    return np.column_stack([(lx - box[0]) / box[1], (ly - box[2]) / box[3]]), pts["transmission_pct"].to_numpy(), box


def _real(u, v, box):
    return 10 ** (u * box[1] + box[0]), 10 ** (v * box[3] + box[2])


def boundary_picks(sub: pd.DataFrame, xk: str, yk: str, threshold: float) -> dict:
    """Candidate wells that would pin the clear/turbid boundary down best."""
    prepared = _norm(sub, xk, yk)
    if prepared is None:
        return {"ok": False, "reason": "Not enough wells on both axes to find a boundary."}
    pts, t, box = prepared
    gx, gy = np.meshgrid(np.linspace(0, 1, GRID), np.linspace(0, 1, GRID))
    cand = np.column_stack([gx.ravel(), gy.ravel()])
    interp = griddata(pts, t, cand, method="linear")
    nearest = griddata(pts, t, cand, method="nearest")
    interp = np.where(np.isnan(interp), nearest, interp)
    d_all = np.hypot(cand[:, None, 0] - pts[None, :, 0], cand[:, None, 1] - pts[None, :, 1])
    dist = d_all.min(axis=1)
    near4 = np.argsort(d_all, axis=1)[:, :4]
    disagree = np.clip(t[near4].std(axis=1) / 40.0, 0, 1)
    closeness = np.exp(-((interp - threshold) / 15.0) ** 2)
    spacing = float(np.median(np.sort(np.hypot(pts[:, None, 0] - pts[None, :, 0], pts[:, None, 1] - pts[None, :, 1]), axis=1)[:, 1])) or 0.05
    score = (dist / spacing) * (0.65 * closeness + 0.35 * disagree)
    picks, chosen = [], []
    for idx in np.argsort(-score):
        if score[idx] <= 0 or len(picks) >= N_PICKS:
            break
        if all(np.hypot(*(cand[idx] - cand[j])) >= MIN_SEPARATION for j in chosen):
            chosen.append(idx)
            x, y = _real(cand[idx, 0], cand[idx, 1], box)
            picks.append({"x": float(x), "y": float(y), "expected_t": round(float(interp[idx]), 1),
                          "gap": round(float(dist[idx] / spacing), 2), "score": round(float(score[idx]), 2)})
    band = closeness > 0.5
    zoom = None
    if band.sum() >= 3:
        bx, by = _real(cand[band, 0], cand[band, 1], box)
        pad = 1.25
        zoom = {"x_min": float(bx.min() / pad), "x_max": float(bx.max() * pad),
                "y_min": float(by.min() / pad), "y_max": float(by.max() * pad)}
    resolution = float(np.mean(dist[band] / spacing)) if band.any() else None
    return {"ok": True, "picks": picks, "zoom": zoom, "band_wells": int(band.sum()),
            "resolution": None if resolution is None else round(resolution, 2),
            "boundary_found": bool(band.sum() >= 3)}


# ---- across pairs --------------------------------------------------------- #
def pair_model(rows: list[dict]) -> dict:
    """Additive polymer + surfactant model of precipitated %, with leave-one-out error and gaps."""
    obs = [(r["polymer"], r["surfactant"], float(r["precipitated_pct"])) for r in rows
           if r.get("polymer") and r.get("surfactant") and r.get("precipitated_pct") is not None]
    merged: dict = {}
    for p, s, v in obs:
        merged.setdefault((p, s), []).append(v)
    obs = [(p, s, float(np.mean(v))) for (p, s), v in merged.items()]  # repeats of a pair count once
    polymers = sorted({o[0] for o in obs})
    surfs = sorted({o[1] for o in obs})
    if len(obs) < 6 or len(polymers) < 2 or len(surfs) < 2:
        return {"ok": False, "reason": f"Need at least 6 polymer x surfactant pairs with 2+ polymers and 2+ surfactants "
                                       f"(have {len(obs)}). Run a few more pairs to start."}

    def design(pairs):
        X = np.zeros((len(pairs), 1 + len(polymers) + len(surfs)))
        X[:, 0] = 1
        for i, (p, s) in enumerate(pairs):
            X[i, 1 + polymers.index(p)] = 1
            X[i, 1 + len(polymers) + surfs.index(s)] = 1
        return X

    def fit(sample, lam=0.3):
        X = design([(p, s) for p, s, _ in sample])
        y = np.array([v for _, _, v in sample])
        pen = np.eye(X.shape[1]) * lam
        pen[0, 0] = 0
        return np.linalg.solve(X.T @ X + pen, X.T @ y), X

    beta, X = fit(obs)
    y = np.array([v for _, _, v in obs])
    resid = y - X @ beta
    loo = []
    for i in range(len(obs)):
        sample = obs[:i] + obs[i + 1:]
        if {p for p, _, _ in sample} >= {obs[i][0]} and {s for _, s, _ in sample} >= {obs[i][1]}:
            b, _ = fit(sample)
            loo.append(obs[i][2] - float((design([(obs[i][0], obs[i][1])]) @ b)[0]))
    rmse = float(np.sqrt(np.mean(np.square(loo)))) if loo else float(np.sqrt(np.mean(resid ** 2)))
    done = {(p, s) for p, s, _ in obs}
    counts_p = {p: sum(1 for o in obs if o[0] == p) for p in polymers}
    counts_s = {s: sum(1 for o in obs if o[1] == s) for s in surfs}
    gaps = []
    for p in polymers:
        for s in surfs:
            if (p, s) in done:
                continue
            pred = float((design([(p, s)]) @ beta)[0])
            lev = 1 / counts_p[p] + 1 / counts_s[s]
            gaps.append({"polymer": p, "surfactant": s, "predicted_pct": round(min(100, max(0, pred)), 1),
                         "plus_minus": round(rmse * float(np.sqrt(1 + lev)), 1),
                         "why": f"{p} has {counts_p[p]} run(s) and {s} has {counts_s[s]}; prediction is uncertain by about "
                                f"\u00b1{rmse * np.sqrt(1 + lev):.0f} points"})
    gaps.sort(key=lambda g: -g["plus_minus"])
    odd = sorted(({"polymer": p, "surfactant": s, "observed_pct": round(v, 1), "expected_pct": round(float(e), 1),
                   "difference": round(v - float(e), 1)} for (p, s, v), e in zip(obs, X @ beta)),
                 key=lambda r: -abs(r["difference"]))
    return {"ok": True, "n_pairs": len(obs), "loo_error": round(rmse, 1), "loo_used": bool(loo),
            "gaps": gaps[:8], "odd_pairs": odd[:6], "n_polymers": len(polymers), "n_surfactants": len(surfs),
            "grid_cells": len(polymers) * len(surfs)}


def recommend(experiment_ids: list[str], xk: str = "surfactant_pct", yk: str = "polymer_pct",
              threshold: float = report.DEFAULT_THRESHOLD, when="equilibrium",
              cutoff: float = report.DEFAULT_CUTOFF) -> dict:
    ids = [str(e).strip() for e in experiment_ids if str(e).strip()]
    if not ids:
        return {"ok": False, "error": "Select at least one experiment."}
    meta = report.library()
    rows, maps = [], []
    for eid in ids:
        df = report.load(eid)
        if df.empty:
            continue
        kin = report.kinetics(df)
        tp = report.pick_time(kin["times"], when, kin["t95"], cutoff)
        sub = df[df["timepoint_minutes"] == tp]
        info = meta.get(eid, {})
        name = str(info.get("experiment_name") or eid)
        metrics = report.plate_metrics(sub, threshold)
        surf, _, poly = name.rpartition(" x ")
        poly = re.sub(r"\s*\(run \d+\)$", "", poly).strip() or info.get("polymer", "")
        rows.append({"experiment_id": eid, "name": name, "polymer": poly, "surfactant": surf or info.get("surfactant_label", ""),
                     "precipitated_pct": metrics["precipitated_pct"]})
        if xk in sub and yk in sub and report._varies(sub[xk]) and report._varies(sub[yk]):
            found = boundary_picks(sub, xk, yk, threshold)
            maps.append({"experiment_id": eid, "name": name, **found})
    pairs = pair_model(rows) if len(rows) > 1 else {"ok": False, "reason": "Select several experiments (a set) to see pair-level advice."}
    maps.sort(key=lambda m: -(m.get("resolution") or 0))
    return {"ok": True, "x_label": report.factor_label(xk), "y_label": report.factor_label(yk), "threshold": threshold,
            "maps": maps[:12], "pairs": pairs, "n_experiments": len(rows)}
