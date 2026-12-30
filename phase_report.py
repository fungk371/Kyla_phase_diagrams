"""Coacervation phase-diagram reports: maps, summary metrics, rankings, dilution curves and kinetics.

A phase diagram here is a map of transmission (%T) over ANY two factors that were varied in the experiment:
surfactant, co-surfactant, polymer, additive / salt, water hardness, pH, or anything stored in the optional
``factors_json`` column. Low %T means turbid (coacervated / precipitated); a well counts as precipitated when its
%T is below the threshold (75 % by default).
"""
from __future__ import annotations

import base64
import io
import json
import math
import re
import warnings

import numpy as np
import pandas as pd
from matplotlib.figure import Figure
from matplotlib.ticker import FixedLocator, FuncFormatter, NullLocator
from scipy.interpolate import RegularGridInterpolator, griddata
from scipy.ndimage import gaussian_filter

import phase_data as data
import phase_store as store

CMAP = "RdYlGn"
OCEAN, NAVY, INK, MUTED = "#4F7C94", "#1F3A5F", "#17324D", "#5a6775"
DEFAULT_THRESHOLD, DEFAULT_CUTOFF = 75.0, 46.0
MAX_PANELS = 24

FACTORS = [
    ("surfactant_pct", "Surfactant (%)"),
    ("polymer_pct", "Polymer (%)"),
    ("cosurfactant_pct", "Co-surfactant (%)"),
    ("cosurf_share_pct", "Co-surfactant share (%)"),
    ("additive_pct", "Additive / salt (%)"),
    ("water_hardness_gpg", "Water hardness (gpg)"),
    ("ph", "pH"),
]
FACTOR_LABEL = dict(FACTORS)
NAME_COLUMN = {"surfactant_pct": "surfactant_name", "polymer_pct": "polymer_name",
               "cosurfactant_pct": "cosurfactant_name"}
GROUPS = {"polymer": "Polymer", "surfactant": "Surfactant", "ph": "pH", "water": "Water", "type": "Experiment type"}


# --------------------------------------------------------------------------- #
# loading
# --------------------------------------------------------------------------- #
def library() -> dict[str, dict]:
    """experiment_id -> organised row (name, polymer, surfactant, pH, water, type, tags, date)."""
    rows = data.enrich_library(store.list_experiments())
    return {str(r["experiment_id"]): r for r in rows}


def load(experiment_id: str) -> pd.DataFrame:
    """Every well x read of one experiment, with one numeric column per factor that exists for it."""
    df = store._all_measurements(str(experiment_id))
    if df.empty:
        return df
    df = df.copy()
    for col in ("transmission_pct", "timepoint_minutes", "surfactant_pct", "polymer_pct", "cosurfactant_pct",
                "water_hardness_gpg", "volume_ADD1", "total_volume_uL"):
        if col in df:
            df[col] = pd.to_numeric(df[col], errors="coerce")
    df = df[df["transmission_pct"].notna()]
    info = data.stock_info(df["solution_concentrations_json"].iloc[0] if len(df) else "")["conc_pct"]
    add_conc = float(info.get("ADD1") or 0)
    if add_conc > 0 and "volume_ADD1" in df and df["volume_ADD1"].fillna(0).gt(0).any():
        df["additive_pct"] = df["volume_ADD1"].fillna(0) * add_conc / df["total_volume_uL"]
    override = data._load(data.TAGS_PATH).get(str(experiment_id), {}).get("ph")
    ph = data.parse_ph(override, df["surfactant_name"].iloc[0] if "surfactant_name" in df else "",
                       df["experiment_name"].iloc[0] if "experiment_name" in df else "", experiment_id)
    if ph:
        df["ph"] = float(ph)
    if "factors_json" in df:
        extra = df["factors_json"].map(lambda s: json.loads(s) if isinstance(s, str) and s.startswith("{") else {})
        for key in sorted({k for d in extra for k in d}):
            df[f"x:{key}"] = pd.to_numeric(extra.map(lambda d, k=key: d.get(k)), errors="coerce")
    cosurf_name = df["cosurfactant_name"].dropna().astype(str) if "cosurfactant_name" in df else pd.Series(dtype=str)
    if len(cosurf_name) and cosurf_name.str.strip().str.lower().ne("none").any() and "surfactant_pct" in df:
        # share of the total surfactant that is co-surfactant (0 for the 100/0 control)
        cosurf = df["cosurfactant_pct"].fillna(0) if "cosurfactant_pct" in df else 0.0
        total = df["surfactant_pct"] + cosurf
        df["cosurf_share_pct"] = np.where(total > 0, 100.0 * cosurf / total.where(total > 0), np.nan)
    return df


def _varies(series: pd.Series) -> bool:
    values = pd.to_numeric(series, errors="coerce").dropna().round(6)
    return values.nunique() > 1


def factor_keys(df: pd.DataFrame) -> list[str]:
    keys = [k for k, _ in FACTORS if k in df and _varies(df[k])]
    return keys + [c for c in df.columns if c.startswith("x:") and _varies(df[c])]


def factor_label(key: str) -> str:
    return FACTOR_LABEL.get(key) or (key[2:] if key.startswith("x:") else key)


def axis_label(df: pd.DataFrame, key: str) -> str:
    """'KG30M concentration (%)' when the component name is known, otherwise the generic factor label."""
    column = NAME_COLUMN.get(key)
    name = str(df[column].dropna().iloc[0]) if column and column in df and df[column].notna().any() else ""
    if name and name.lower() != "none" and key.endswith("_pct"):
        return f"{name} concentration (%)"
    return factor_label(key)


def available_factors(experiment_ids: list[str], frames: dict | None = None) -> list[dict]:
    """Factors that vary in at least one selected experiment, most widely varied first."""
    counts: dict[str, int] = {}
    for eid in experiment_ids:
        df = frames[eid] if frames is not None else load(eid)
        for key in factor_keys(df) if not df.empty else []:
            counts[key] = counts.get(key, 0) + 1
    order = [k for k, _ in FACTORS]
    keys = sorted(counts, key=lambda k: (-counts[k], order.index(k) if k in order else 99, k))
    return [{"key": k, "label": factor_label(k), "n": counts[k]} for k in keys]


SERIES_SKIP = {"surfactant_pct", "polymer_pct", "cosurfactant_pct"}


def series_value(df: pd.DataFrame, key: str):
    """The experiment's setting for a third variable (median over wells), or None if it was not recorded."""
    if key not in df:
        return None
    value = pd.to_numeric(df[key], errors="coerce").median()
    return None if pd.isna(value) else float(value)


def series_factors(experiment_ids: list[str], frames: dict | None = None) -> list[dict]:
    """Third-variable choices: settings that are fixed within each plate but differ between the selected experiments
    (co-surfactant share, pH, water hardness, additive ...). Each level is one plate, so a 3-variable study is a series."""
    values: dict[str, dict[str, float]] = {}
    for eid in experiment_ids:
        df = frames[eid] if frames is not None else load(eid)
        if df.empty:
            continue
        for key in [k for k, _ in FACTORS if k not in SERIES_SKIP] + [c for c in df.columns if c.startswith("x:")]:
            value = series_value(df, key)
            if value is not None:
                values.setdefault(key, {})[str(eid)] = round(value, 6)
    order = [k for k, _ in FACTORS]
    out = [{"key": k, "label": factor_label(k), "levels": sorted(set(v.values())), "n": len(v)}
           for k, v in values.items() if len(set(v.values())) >= 2]
    return sorted(out, key=lambda f: (order.index(f["key"]) if f["key"] in order else 99, f["key"]))


def factor_choices(experiment_ids: list[str]) -> tuple[list[dict], list[dict]]:
    """(axis factors, third-variable factors), loading each experiment once."""
    frames = {eid: load(eid) for eid in experiment_ids}
    return available_factors(experiment_ids, frames), series_factors(experiment_ids, frames)


# --------------------------------------------------------------------------- #
# kinetics and metrics (same definitions as the technical report)
# --------------------------------------------------------------------------- #
def kinetics(df: pd.DataFrame) -> dict:
    """Plate-average %T per read and t95 = first read at which the average reaches 95 % of its final value."""
    avg = df.groupby("timepoint_minutes")["transmission_pct"].mean()
    times, values = [float(t) for t in avg.index], [float(v) for v in avg.values]
    if not times:
        return {"times": [], "avg": [], "t95": None}
    target = 0.95 * values[-1]
    t95 = next((t for t, v in zip(times, values) if v >= target), times[-1])
    return {"times": times, "avg": values, "t95": t95}


def pick_time(times: list[float], when, t95, cutoff: float) -> float:
    if not times:
        return 0.0
    if when == "last":
        return times[-1]
    if when == "cutoff":
        return min(times, key=lambda t: abs(t - cutoff))
    if isinstance(when, (int, float)):
        return min(times, key=lambda t: abs(t - float(when)))
    target = t95 if t95 is not None else times[-1]
    return min(times, key=lambda t: abs(t - target))


def plate_metrics(sub: pd.DataFrame, threshold: float) -> dict:
    t = sub["transmission_pct"].dropna()
    if t.empty:
        return {"precipitated_pct": None, "strength": None, "mean_t": None, "n_wells": 0}
    cloudy = t[t < threshold]
    return {"precipitated_pct": round(100.0 * len(cloudy) / len(t), 1),
            "strength": round(float((100.0 - cloudy).mean()), 1) if len(cloudy) else 0.0,
            "mean_t": round(float(t.mean()), 1), "n_wells": int(len(t))}


def response_class(pct) -> str:
    if pct is None:
        return ""
    return "Negligible" if pct < 5 else "Limited" if pct < 25 else "Moderate" if pct < 50 else "Broad"


def kinetic_class(t95, times, cutoff: float, pct) -> str:
    if t95 is None or pct is None or pct < 5:
        return ""
    first_two = times[1] if len(times) > 1 else times[0]
    return "Immediate" if t95 <= first_two else ("Slow" if t95 > cutoff else "Progressive")


# --------------------------------------------------------------------------- #
# maps
# --------------------------------------------------------------------------- #
def _scale(values: pd.Series) -> str:
    lo, hi = float(values.min()), float(values.max())
    return "log" if lo > 0 and hi / lo >= 10 else "linear"


def _grid(sub: pd.DataFrame, xk: str, yk: str, n: int, sx: str, sy: str):
    """Interpolated %T on an n x n grid (averaging replicate wells first), in the plotted scale."""
    pts = sub[[xk, yk, "transmission_pct"]].dropna()
    pts = pts.assign(**{xk: pts[xk].round(6), yk: pts[yk].round(6)}).groupby([xk, yk], as_index=False).mean()
    if pts[xk].nunique() < 3 or pts[yk].nunique() < 3:
        raise ValueError("not enough distinct levels on both axes")
    tx = np.log10(pts[xk]) if sx == "log" else pts[xk].to_numpy(float)
    ty = np.log10(pts[yk]) if sy == "log" else pts[yk].to_numpy(float)
    tx, ty = np.asarray(tx, float), np.asarray(ty, float)
    gx, gy = np.linspace(tx.min(), tx.max(), n), np.linspace(ty.min(), ty.max(), n)
    GX, GY = np.meshgrid(gx, gy)
    unit = lambda v, a: (v - a.min()) / ((a.max() - a.min()) or 1.0)  # noqa: E731
    xy = np.column_stack([unit(tx, tx), unit(ty, ty)])
    target = (unit(GX, tx), unit(GY, ty))
    z = pts["transmission_pct"].to_numpy(float)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        Z = griddata(xy, z, target, method="linear")
        if np.isnan(Z).any():
            Z = np.where(np.isnan(Z), griddata(xy, z, target, method="nearest"), Z)
    Z = gaussian_filter(Z, sigma=max(1.0, n / 150.0), mode="nearest")
    X = 10 ** GX if sx == "log" else GX
    Y = 10 ** GY if sy == "log" else GY
    return X, Y, np.clip(Z, 0, 100)


def _nice_ticks(lo: float, hi: float, scale: str) -> list[float]:
    if scale == "linear":
        step = (hi - lo) / 5 or 1
        mag = 10 ** math.floor(math.log10(step))
        step = min((m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= step), default=step)
        first = math.ceil(lo / step) * step
        return [round(first + i * step, 10) for i in range(int((hi - first) / step) + 1)]
    ticks = [m * 10.0 ** e for e in range(math.floor(math.log10(lo)) - 1, math.ceil(math.log10(hi)) + 1)
             for m in (1, 2, 5)]
    ticks = [t for t in ticks if lo * 0.95 <= t <= hi * 1.05]
    while len(ticks) > 7:
        ticks = ticks[::2]
    return ticks


def _style_axis(ax, sub, xk, yk, sx, sy, small: bool):
    ax.set_xscale("log" if sx == "log" else "linear")
    ax.set_yscale("log" if sy == "log" else "linear")
    for axis, key, scale in ((ax.xaxis, xk, sx), (ax.yaxis, yk, sy)):
        lo, hi = float(sub[key].min()), float(sub[key].max())
        ticks = _nice_ticks(lo, hi, scale)
        if small and len(ticks) > 4:
            ticks = ticks[::2]
        axis.set_major_locator(FixedLocator(ticks))
        axis.set_minor_locator(NullLocator())
        axis.set_major_formatter(FuncFormatter(lambda v, _p: f"{v:g}"))
    ax.tick_params(labelsize=6.5 if small else 9, length=2)
    ax.grid(True, color="white", alpha=0.35, lw=0.5)


def draw_map(ax, sub, xk, yk, threshold, *, n=200, small=False, title=None, tag=None, show_wells=True):
    sx, sy = _scale(sub[xk]), _scale(sub[yk])
    X, Y, Z = _grid(sub, xk, yk, n, sx, sy)
    filled = ax.contourf(X, Y, Z, levels=np.linspace(0, 100, 21), cmap=CMAP, vmin=0, vmax=100)
    ax.contour(X, Y, Z, levels=[threshold], colors="black", linewidths=1.0 if small else 1.6)
    if show_wells:
        ax.scatter(sub[xk], sub[yk], s=2 if small else 5, c="#33404d", alpha=0.35, linewidths=0, zorder=3)
    _style_axis(ax, sub, xk, yk, sx, sy, small)
    pct = 100.0 * float((sub["transmission_pct"] < threshold).mean())
    label = tag if tag is not None else f"{pct:.0f}% precipitated"
    size = 7.5 if small else 11
    ax.annotate(label, xy=(0, 1), xycoords="axes fraction", xytext=(0, 3), textcoords="offset points", va="bottom",
                ha="left", color="white", fontsize=size, fontweight="bold", annotation_clip=False,
                bbox=dict(boxstyle="round,pad=0.28", fc=OCEAN, ec="none"))
    if title:
        ax.set_title(title, loc="left", fontsize=8.5 if small else 12.5, fontweight="bold", color=INK,
                     pad=size * 1.9 + 4)
    return filled


def _png(fig, dpi=105) -> str:
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=dpi, facecolor="white", bbox_inches="tight")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _short(row: dict) -> str:
    """Panel title: the standard experiment name ('SLS x N3196'), falling back to 'Surfactant x Polymer'."""
    name = str(row.get("experiment_name") or "").strip()
    if " x " in name:
        return name
    surf, poly = str(row.get("surfactant_label") or "").strip(), str(row.get("polymer") or "").strip()
    return f"{surf} \u00d7 {poly}" if surf and poly else str(name or row.get("experiment_id"))


def render_maps(panels: list[dict], xk: str, yk: str, threshold: float, title: str, when_text: str) -> str:
    n = len(panels)
    cols = 1 if n == 1 else 2 if n <= 4 else 3 if n <= 9 else 4
    rows = math.ceil(n / cols)
    small = n > 4
    size = 5.2 if n == 1 else 4.1 if not small else 3.4
    fig = Figure(figsize=(size * cols + 1.4, size * rows + 1.3))
    axes = fig.subplots(rows, cols, squeeze=False)
    for ax in axes.flat:
        ax.set_visible(False)
    filled = None
    for i, p in enumerate(panels):
        ax = axes[i // cols][i % cols]
        ax.set_visible(True)
        filled = draw_map(ax, p["df"], xk, yk, threshold, small=small, n=170 if n > 4 else 220,
                          title=p["title"], tag=p.get("tag"))
        ax.set_box_aspect(1)
        if n == 1:
            ax.set_xlabel(axis_label(p["df"], xk), fontsize=10, style="italic")
            ax.set_ylabel(axis_label(p["df"], yk), fontsize=10, style="italic")
    if n > 1:
        fig.supxlabel(f"{factor_label(xk)}{'  (log scale)' if _scale(panels[0]['df'][xk]) == 'log' else ''}",
                      fontsize=10, color=MUTED, y=0.05)
        fig.supylabel(f"{factor_label(yk)}{'  (log scale)' if _scale(panels[0]['df'][yk]) == 'log' else ''}",
                      fontsize=10, color=MUTED)
    fig.suptitle(title, fontsize=14, fontweight="bold", color=INK, y=0.995)
    fig.tight_layout(rect=(0.01, 0.07, 0.9, 0.96))
    cax = fig.add_axes([0.93, 0.25, 0.016, 0.5])
    cbar = fig.colorbar(filled, cax=cax)
    cbar.set_label("Transmission (%T)", fontsize=9)
    cbar.set_ticks([0, 25, 50, 75, 90])
    cbar.ax.tick_params(labelsize=8)
    fig.text(0.5, 0.005, f"Tag = % of wells precipitated (< {threshold:g} %T) {when_text}. Black line = {threshold:g} %T; "
             "green = clear, orange/red = turbid.", ha="center", fontsize=8.5, color=MUTED)
    return _png(fig)


# --------------------------------------------------------------------------- #
# dilution-curve analogues and kinetics overlay
# --------------------------------------------------------------------------- #
def auto_ratios(panels: list[dict], xk: str, yk: str) -> list[float]:
    """Four fixed x:y ratios spread across the ratios the design actually covers."""
    lo, hi = [], []
    for p in panels:
        d = p["df"]
        lo.append(float(d[xk].min()) / float(d[yk].max()))
        hi.append(float(d[xk].max()) / float(d[yk].min()))
    a, b = max(lo), min(hi)
    if not a < b:
        a, b = float(np.median(lo)), float(np.median(hi))
    nice = [m * 10.0 ** e for e in range(-3, 6) for m in (1, 2, 5) if a <= m * 10.0 ** e <= b]
    if len(nice) > 4:
        nice = [nice[round(i)] for i in np.linspace(0, len(nice) - 1, 4)]
    return nice or [float(f"{np.sqrt(a * b):.2g}")]


def render_curves(panels: list[dict], xk: str, yk: str, threshold: float, ratios: list[float], when_text: str) -> str:
    n = len(panels)
    cols = 1 if n == 1 else 2 if n <= 4 else 3
    rows = math.ceil(n / cols)
    fig = Figure(figsize=(4.6 * cols + 0.6, 3.5 * rows + 1.1))
    axes = fig.subplots(rows, cols, squeeze=False, sharey=True)
    for ax in axes.flat:
        ax.set_visible(False)
    palette = ["#1F3A5F", "#4F7C94", "#C58B2B", "#B5523B", "#6B8E5A", "#7A6A9B"]
    for i, p in enumerate(panels):
        ax = axes[i // cols][i % cols]
        ax.set_visible(True)
        d = p["df"]
        sx, sy = _scale(d[xk]), _scale(d[yk])
        X, Y, Z = _grid(d, xk, yk, 220, sx, sy)
        gx, gy = (np.log10(X[0]) if sx == "log" else X[0]), (np.log10(Y[:, 0]) if sy == "log" else Y[:, 0])
        interp = RegularGridInterpolator((gy, gx), Z, bounds_error=False, fill_value=None)
        for j, ratio in enumerate(ratios):
            lo = max(d[xk].min(), ratio * d[yk].min())
            hi = min(d[xk].max(), ratio * d[yk].max())
            if not lo < hi:
                continue
            t = np.geomspace(lo, hi, 60)
            px, py = t, t / ratio
            pts = np.column_stack([np.log10(py) if sy == "log" else py, np.log10(px) if sx == "log" else px])
            ax.plot(t, interp(pts), lw=2, color=palette[j % len(palette)], label=f"{ratio:g} : 1")
        ax.axhline(threshold, color="black", ls=":", lw=1.2)
        ax.set_xscale("log")
        ax.xaxis.set_major_locator(FixedLocator(_nice_ticks(float(d[xk].min()), float(d[xk].max()), "log")))
        ax.xaxis.set_minor_locator(NullLocator())
        ax.invert_xaxis()
        ax.set_ylim(0, 100)
        ax.grid(True, alpha=0.3)
        ax.set_title(p["title"], loc="left", fontsize=10, fontweight="bold", color=INK)
        ax.tick_params(labelsize=8)
        ax.xaxis.set_major_formatter(FuncFormatter(lambda v, _p: f"{v:g}"))
        if i // cols == rows - 1 or i + cols >= n:
            ax.set_xlabel(f"{factor_label(xk)}  \u2014 diluting \u2192", fontsize=8.5)
        if i % cols == 0:
            ax.set_ylabel("Transmission (%T)", fontsize=9)
        if i == 0:
            ax.legend(title=f"{factor_label(xk).split(' (')[0]} : {factor_label(yk).split(' (')[0]}", fontsize=7.5,
                      title_fontsize=7.5, loc="lower left")
    fig.suptitle("Dilution-curve analogues: fixed ratios traced through each map", fontsize=13, fontweight="bold",
                 color=INK, y=0.995)
    fig.tight_layout(rect=(0, 0.04, 1, 0.96))
    fig.text(0.5, 0.005, f"Each line keeps the ratio fixed while both concentrations fall (left to right), {when_text}. "
             f"Dotted line = {threshold:g} %T.", ha="center", fontsize=8.5, color=MUTED)
    return _png(fig)


def render_kinetics(items: list[dict], threshold: float) -> str:
    fig = Figure(figsize=(9.4, 5.2))
    ax = fig.subplots()
    palette = ["#1F3A5F", "#4F7C94", "#C58B2B", "#B5523B", "#6B8E5A", "#7A6A9B", "#8C8C8C", "#2E9E9E"]
    for i, it in enumerate(items):
        k = it["kin"]
        color = palette[i % len(palette)]
        ax.plot(k["times"], k["avg"], "-o", ms=3.5, lw=1.8, color=color,
                label=f"{it['title']}  (t95 {k['t95']:.1f} min)" if k["t95"] is not None else it["title"])
        if k["t95"] is not None:
            ax.axvline(k["t95"], color=color, lw=0.7, ls="--", alpha=0.45)
    ax.axhline(threshold, color="black", ls=":", lw=1.2)
    ax.set_ylim(0, 100)
    ax.set_xlabel("Read time (min)")
    ax.set_ylabel("Plate-average transmission (%T)")
    ax.grid(True, alpha=0.3)
    ax.legend(fontsize=8, loc="center left", bbox_to_anchor=(1.01, 0.5), frameon=False)
    ax.set_title("Kinetics: plate-average %T over time (dashed line = t95)", loc="left", fontsize=12.5,
                 fontweight="bold", color=INK)
    fig.tight_layout()
    return _png(fig)


def z_text(zk: str, value: float) -> str:
    """'Co-surfactant share = 25 %' for a third-variable level."""
    label = factor_label(zk)
    unit = re.search(r"\(([^)]*)\)\s*$", label)
    name = re.sub(r"\s*\([^)]*\)\s*$", "", label)
    return f"{name} = {value:g}" + (f" {unit.group(1)}" if unit else "")


def render_stack3d(title: str, panels: list[dict], xk: str, yk: str, zk: str, threshold: float, when_text: str) -> str:
    """3D phase map: one %T surface per level of the third variable, stacked along the vertical axis."""
    from matplotlib.cm import ScalarMappable
    from matplotlib.colors import Normalize

    levels = sorted(panels, key=lambda p: p["z"])
    allx = pd.concat([p["df"][xk] for p in levels])
    ally = pd.concat([p["df"][yk] for p in levels])
    sx, sy = _scale(allx), _scale(ally)
    to_axis = lambda v, s: np.log10(v) if s == "log" else v  # noqa: E731
    fig = Figure(figsize=(8.6, 6.6))
    ax = fig.add_subplot(111, projection="3d")
    for i, p in enumerate(levels):
        X, Y, Z = _grid(p["df"], xk, yk, 110, sx, sy)
        gx, gy = to_axis(X, sx), to_axis(Y, sy)
        ax.contourf(gx, gy, Z, zdir="z", offset=i, levels=np.linspace(0, 100, 21), cmap=CMAP, vmin=0, vmax=100, alpha=0.95)
        ax.contour(gx, gy, Z, zdir="z", offset=i, levels=[threshold], colors="black", linewidths=1.6)
    n = len(levels)
    ax.set_zlim(-0.2, n - 0.8)
    ax.set_zticks(range(n))
    ax.set_zticklabels([f"{p['z']:g}" for p in levels], fontsize=9)
    for set_ticks, set_labels, lo, hi, scale in ((ax.set_xticks, ax.set_xticklabels, allx.min(), allx.max(), sx),
                                                  (ax.set_yticks, ax.set_yticklabels, ally.min(), ally.max(), sy)):
        ticks = _nice_ticks(float(lo), float(hi), scale)
        set_ticks([to_axis(t, scale) for t in ticks])
        set_labels([f"{t:g}" for t in ticks], fontsize=8)
    ax.set_xlim(to_axis(allx.min(), sx), to_axis(allx.max(), sx))
    ax.set_ylim(to_axis(ally.min(), sy), to_axis(ally.max(), sy))
    ax.set_xlabel(factor_label(xk) + ("  (log)" if sx == "log" else ""), fontsize=9, labelpad=8)
    ax.set_ylabel(factor_label(yk) + ("  (log)" if sy == "log" else ""), fontsize=9, labelpad=8)
    ax.set_zlabel(factor_label(zk), fontsize=9, labelpad=4)
    ax.view_init(elev=28, azim=-58)
    ax.set_box_aspect((1, 1, 1))
    fig.suptitle(title, fontsize=13, fontweight="bold", color=INK, y=0.97)
    cax = fig.add_axes([0.9, 0.3, 0.018, 0.4])
    cbar = fig.colorbar(ScalarMappable(norm=Normalize(0, 100), cmap=CMAP), cax=cax)
    cbar.set_label("Transmission (%T)", fontsize=9)
    cbar.set_ticks([0, 25, 50, 75, 90])
    fig.text(0.5, 0.015, f"One map per {z_text(zk, 0).split(' =')[0].lower()} level, {when_text}. Black line = {threshold:g} %T; "
             "green = clear, orange/red = turbid.", ha="center", fontsize=8.5, color=MUTED)
    return _png(fig, dpi=110)


# --------------------------------------------------------------------------- #
# plain-language summary
# --------------------------------------------------------------------------- #
def _eta_squared(values: pd.Series, groups: pd.Series) -> float | None:
    frame = pd.DataFrame({"v": values, "g": groups}).dropna()
    if frame["g"].nunique() < 2 or len(frame) < 4 or frame["g"].nunique() == len(frame):
        return None
    total = ((frame["v"] - frame["v"].mean()) ** 2).sum()
    if total <= 0:
        return None
    between = frame.groupby("g")["v"].apply(lambda s: len(s) * (s.mean() - frame["v"].mean()) ** 2).sum()
    return float(between / total)


def group_value(row: dict, group: str) -> str:
    if group == "polymer":
        return str(row.get("polymer") or "").strip()
    if group == "surfactant":
        return str(row.get("surfactant_label") or "").strip()
    if group == "ph":
        return f"pH {row['ph']}" if row.get("ph") else ""
    if group == "water":
        return str(row.get("water") or "")
    if group == "type":
        return str(row.get("type") or "")
    return ""


def write_summary(rows: list[dict], group_by: str, xl: str, yl: str, threshold: float, when_text: str,
                  cutoff: float) -> list[dict]:
    out: list[dict] = []
    n = len(rows)
    out.append({"title": "What was mapped", "text": (
        f"{n} experiment{'s' if n != 1 else ''} mapped with {xl} on the x-axis and {yl} on the y-axis, {when_text}. "
        f"A well counts as precipitated (turbid, coacervated) when its transmission is below {threshold:g} %T. "
        "Three numbers describe each map: the share of wells precipitated, the strength (average turbidity of the "
        "precipitated wells, 100 minus %T) and the mean %T over all wells.")})
    ranked = [r for r in rows if r["precipitated_pct"] is not None]
    if not ranked:
        return out
    top, bottom = ranked[0], ranked[-1]
    line = (f"{top['name']} gives the broadest response: {top['precipitated_pct']:g}% of wells precipitated, strength "
            f"{top['strength']:g}, mean %T {top['mean_t']:g}.")
    if n > 1:
        line += f" At the other end, {bottom['name']} reaches {bottom['precipitated_pct']:g}%."
    negligible = [r["name"] for r in ranked if r["precipitated_pct"] < 5]
    if negligible and n > 1:
        shown = ", ".join(negligible[:5]) + (f" and {len(negligible) - 5} more" if len(negligible) > 5 else "")
        line += (f" {len(negligible)} of {n} {'shows' if len(negligible) == 1 else 'show'} negligible coacervation "
                 f"(under 5% of wells): {shown}.")
    out.append({"title": "Headline", "text": line})

    if n >= 6:
        scores = []
        for g, label in GROUPS.items():
            groups = pd.Series([group_value(r, g) or None for r in ranked])
            eta = _eta_squared(pd.Series([r["precipitated_pct"] for r in ranked]), groups)
            if eta is not None:
                scores.append((eta, g, label))
        if scores:
            scores.sort(reverse=True)
            text = "; ".join(f"{label if label == 'pH' else label.lower()} {eta * 100:.0f}%" for eta, _g, label in scores)
            out.append({"title": "What organises the response", "text": (
                f"Share of the spread in precipitated wells explained by each grouping: {text}. Higher means that "
                "grouping sorts the experiments more cleanly. Groupings overlap (the same polymer is often run in "
                "one surfactant), so read this as a guide, not a proof.")})
    if group_by in GROUPS and n >= 2:
        buckets: dict[str, list[float]] = {}
        for r in ranked:
            key = group_value(r, group_by)
            if key:
                buckets.setdefault(key, []).append(r["precipitated_pct"])
        if len(buckets) >= 2:
            ordered = sorted(buckets.items(), key=lambda kv: -np.mean(kv[1]))
            parts = [f"{k}: average {np.mean(v):.0f}% (range {min(v):.0f}\u2013{max(v):.0f}%, n = {len(v)})"
                     for k, v in ordered[:8]]
            out.append({"title": f"By {GROUPS[group_by].lower()}", "text": "; ".join(parts) + "."})

    slow = [r for r in ranked if r["kinetic_class"] == "Slow"]
    fast = [r for r in ranked if r["kinetic_class"] == "Immediate"]
    if slow or fast:
        bits = []
        if fast:
            bits.append(f"{len(fast)} {'reaches' if len(fast) == 1 else 'reach'} the final response by the first reads")
        if slow:
            names = ", ".join(f"{r['name']} (t95 {r['t95']:g} min)" for r in slow[:4])
            bits.append(f"{len(slow)} {'is' if len(slow) == 1 else 'are'} still developing past {cutoff:g} min: {names}")
        text = "; ".join(bits)
        out.append({"title": "Timing", "text": text[0].upper() + text[1:] + ". For slow systems, maps at a common "
                    "time are pre-equilibrium snapshots."})
    out.append({"title": "How to read this", "text": (
        "These are optical, chemistry-relative screens: they show where and how strongly turbidity develops, not "
        "the composition or morphology of the precipitate. Maps are interpolated between wells; replicate wells are "
        "averaged. Treat ranking as relative to the conditions tested.")})
    return out


# --------------------------------------------------------------------------- #
# report
# --------------------------------------------------------------------------- #
def build_report(experiment_ids: list[str], xk: str = "surfactant_pct", yk: str = "polymer_pct",
                 threshold: float = DEFAULT_THRESHOLD, when="equilibrium", cutoff: float = DEFAULT_CUTOFF,
                 group_by: str = "polymer", ratios: list[float] | None = None, title: str = "",
                 zk: str = "", view: str = "auto") -> dict:
    """``zk`` = optional third variable (a setting that differs between the selected plates, e.g. co-surfactant share).
    ``view``: auto (2D maps, plus 3D when a third variable is set), 2d, or 3d (3D only)."""
    ids = [str(e).strip() for e in experiment_ids if str(e).strip()]
    if not ids:
        return {"ok": False, "error": "Select at least one experiment."}
    zk = str(zk or "").strip()
    if zk in (xk, yk):
        return {"ok": False, "error": "The third variable must differ from the x and y axes."}
    view = view if view in ("auto", "2d", "3d") else "auto"
    meta = library()
    xl_default, yl_default = factor_label(xk), factor_label(yk)
    rows, panels, notes = [], [], []
    for eid in ids:
        df = load(eid)
        info = meta.get(eid, {"experiment_id": eid})
        name = str(info.get("experiment_name") or eid)
        if df.empty:
            notes.append(f"{name}: no measurements.")
            continue
        kin = kinetics(df)
        tp = pick_time(kin["times"], when, kin["t95"], cutoff)
        sub = df[df["timepoint_minutes"] == tp]
        metrics = plate_metrics(sub, threshold)
        system = name.rsplit(" x ", 1)[0] if " x " in name else ""  # standard surfactant system, e.g. SCG, 8/7/2 SLE3S SLS CAPB
        zval = series_value(sub, zk) if zk else None
        row = {"experiment_id": eid, "name": name, "surfactant": system or info.get("surfactant_label", ""),
               "polymer": info.get("polymer", ""), "ph": info.get("ph", ""), "water": info.get("water", ""),
               "type": info.get("type", ""), "read_min": round(tp, 1), "t95": None if kin["t95"] is None else round(kin["t95"], 1),
               **metrics, "response": response_class(metrics["precipitated_pct"]),
               "kinetic_class": kinetic_class(kin["t95"], kin["times"], cutoff, metrics["precipitated_pct"]),
               "surfactant_label": info.get("surfactant_label", ""), "z": zval, "df": None}
        import phase_quality  # local import: phase_quality imports this module

        q = phase_quality.run_quality(df, when, cutoff)
        row["quality"], row["quality_level"] = q["score"], q["level"]
        if q["level"] != "green":
            notes.append(f"{name}: run quality {q['score']}/100 ({'; '.join(q['reasons'])}).")
        rows.append(row)
        usable = (xk in df and yk in df and _varies(sub[xk]) and _varies(sub[yk]))
        if not usable:
            notes.append(f"{name}: {xl_default} and {yl_default} are not both varied here, so it is in the table "
                         "but not on the maps.")
            continue
        if zk and zval is None:
            notes.append(f"{name}: no value for {factor_label(zk)}, so it is left out of the 3-variable views.")
        title_text = _short({**info, "experiment_name": name})
        if zval is not None:
            title_text += f"\n{z_text(zk, zval)}"
        panels.append({"row": row, "df": sub, "kin": kin, "title": title_text, "z": zval})
    rows = [r for r in rows if r["precipitated_pct"] is not None]
    rows.sort(key=lambda r: (-(r["precipitated_pct"] or 0), -(r["strength"] or 0)))
    for i, r in enumerate(rows, 1):
        r["rank"] = i
    if not rows:
        return {"ok": False, "error": "No measurements found for the selected experiments.", "notes": notes}

    rank_of = {r["experiment_id"]: r["rank"] for r in rows}
    panels.sort(key=lambda p: (group_value(p["row"], group_by) if group_by in GROUPS else "",
                               p["z"] if p["z"] is not None else float("inf"), rank_of[p["row"]["experiment_id"]]))
    shown = panels[:MAX_PANELS]
    if len(panels) > MAX_PANELS:
        notes.append(f"Maps show the first {MAX_PANELS} of {len(panels)} experiments; the table lists all.")
    when_text = {"equilibrium": "at each experiment's t95 read", "last": "at each experiment's last read",
                 "cutoff": f"at the read nearest {cutoff:g} min"}.get(when, f"at the read nearest {when} min")
    result: dict = {"ok": True, "notes": notes, "when_text": when_text,
                    "settings": analysis_settings(xk, yk, threshold, when, cutoff, group_by, len(rows), zk, view)}
    result["table"] = [{k: v for k, v in r.items() if k != "df"} for r in rows]
    result["summary"] = write_summary(rows, group_by, xl_default, yl_default, threshold, when_text, cutoff)
    if zk:
        by_z = z_summary(rows, zk)
        if by_z:
            result["summary"].insert(1, by_z)
    if shown:
        heading = (title or "").strip() or (f"{shown[0]['title']}" if len(shown) == 1 else
                                            f"Coacervation phase diagrams: {xl_default} vs {yl_default}"
                                            + (f", by {factor_label(zk).split(' (')[0].lower()}" if zk else ""))
        want_3d = bool(zk) and view in ("auto", "3d")
        if view != "3d" or not zk:
            result["map_image"] = render_maps(shown, xk, yk, threshold, heading, when_text)
        if view == "3d" and not zk:
            notes.append("A 3D view needs a third variable; showing the 2D maps instead.")
        if want_3d:
            result["map3d_images"] = stack_images(shown, group_by, xk, yk, zk, threshold, when_text, notes)
        concentration = xk.endswith("_pct") and yk.endswith("_pct")
        if concentration:
            used = ratios or auto_ratios(shown, xk, yk)
            result["ratios"] = used
            curve_panels = shown[:9]
            if len(shown) > len(curve_panels):
                notes.append(f"Dilution curves show the first {len(curve_panels)} of {len(shown)} mapped experiments.")
            try:
                result["curves_image"] = render_curves(curve_panels, xk, yk, threshold, used, when_text)
            except Exception as exc:  # noqa: BLE001
                notes.append(f"Dilution curves could not be drawn: {exc}")
        else:
            notes.append("Dilution-curve analogues need two concentration axes, so they are skipped for this choice.")
        kin_items = _pick_kinetics(shown, rows)
        result["kinetics_image"] = render_kinetics(kin_items, threshold)
    else:
        notes.append("None of the selected experiments varied both chosen factors, so no maps were drawn.")
    return result


def z_summary(rows: list[dict], zk: str) -> dict | None:
    """How the response moves with the third variable (average over the experiments at each level)."""
    levels: dict[float, list[float]] = {}
    for r in rows:
        if r.get("z") is not None and r["precipitated_pct"] is not None:
            levels.setdefault(round(r["z"], 6), []).append(r["precipitated_pct"])
    if len(levels) < 2:
        return None
    ordered = sorted(levels.items())
    parts = [f"{z_text(zk, z)}: {np.mean(v):.0f}% of wells precipitated (n = {len(v)})" for z, v in ordered]
    first, last = np.mean(ordered[0][1]), np.mean(ordered[-1][1])
    change = last - first
    trend = ("is about the same" if abs(change) < 3 else
             f"is {abs(change):.0f} points {'higher' if change > 0 else 'lower'}")
    return {"title": f"Effect of {factor_label(zk).split(' (')[0].lower()}",
            "text": "; ".join(parts) + f". From the lowest to the highest level the precipitated share {trend}. "
                    "Each level is a separate plate, so small differences can be run-to-run variation."}


def stack_images(panels: list[dict], group_by: str, xk: str, yk: str, zk: str, threshold: float, when_text: str,
                 notes: list[str]) -> list[dict]:
    """One 3D stack per polymer / pH / water combination that has at least two levels of the third variable."""
    groups: dict[tuple, list[dict]] = {}
    for p in panels:
        if p["z"] is None:
            continue
        r = p["row"]
        groups.setdefault((r.get("polymer") or "", r.get("ph") or "", r.get("water") or ""), []).append(p)
    out = []
    for (polymer, ph, water), items in sorted(groups.items()):
        distinct = {round(p["z"], 6) for p in items}
        label = " \u00b7 ".join(x for x in (polymer, f"pH {ph}" if ph else "", water) if x) or "experiments"
        if len(distinct) < 2:
            notes.append(f"3D view skipped for {label}: it has only one level of {factor_label(zk)}.")
            continue
        if len(out) >= 6:
            notes.append("3D views show the first 6 groups; narrow the selection to see the others.")
            break
        # replicate plates at one level: keep the strongest-quality one (first after sorting) for the surface
        seen, picked = set(), []
        for p in sorted(items, key=lambda p: (p["z"], -(p["row"].get("quality") or 0))):
            if round(p["z"], 6) not in seen:
                seen.add(round(p["z"], 6))
                picked.append(p)
        if len(items) > len(picked):
            notes.append(f"3D view for {label}: {len(items) - len(picked)} repeat plate(s) at the same level are shown in the 2D "
                         "maps only.")
        try:
            image = render_stack3d(f"{label}: {xl_short(xk)} x {xl_short(yk)} x {factor_label(zk).split(' (')[0].lower()}",
                                   picked, xk, yk, zk, threshold, when_text)
        except Exception as exc:  # noqa: BLE001
            notes.append(f"3D view for {label} could not be drawn: {exc}")
            continue
        out.append({"title": label, "image": image, "levels": sorted(distinct)})
    return out


def xl_short(key: str) -> str:
    return factor_label(key).split(" (")[0].lower()


def analysis_settings(xk, yk, threshold, when, cutoff, group_by, n_experiments, zk="", view="auto") -> list[tuple[str, str]]:
    """What produced this report, so it can be reproduced or questioned months later."""
    import datetime as dt
    import subprocess

    try:
        version = subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True,
                                 timeout=3, cwd=str(__import__("pathlib").Path(__file__).parent)).stdout.strip()
    except Exception:  # noqa: BLE001
        version = ""
    read = {"equilibrium": "each experiment's t95 read", "last": "each experiment's last read",
            "cutoff": f"the read nearest {cutoff:g} min"}.get(when, f"the read nearest {when} min")
    return [("Report date", dt.date.today().isoformat()), ("Experiments", str(n_experiments)),
            ("Map axes", f"{factor_label(xk)} (x) vs {factor_label(yk)} (y)"),
            *([("Third variable", f"{factor_label(zk)} ({'3D stack' if view != '2d' else '2D maps only'})")] if zk else []),
            ("Read analysed", read),
            ("Precipitated if %T below", f"{threshold:g}"), ("Grouped by", GROUPS.get(group_by, "none")),
            ("Site version", version or "unversioned")]


def build_difference(id_a: str, id_b: str, xk: str = "surfactant_pct", yk: str = "polymer_pct",
                     threshold: float = DEFAULT_THRESHOLD, when="equilibrium", cutoff: float = DEFAULT_CUTOFF) -> dict:
    """Difference map: where does A form more (or less) coacervate than B over the shared composition range."""
    meta = library()
    subs, names = [], []
    for eid in (id_a, id_b):
        df = load(eid)
        if df.empty or xk not in df or yk not in df:
            return {"ok": False, "error": f"{meta.get(eid, {}).get('experiment_name', eid)} has no measurements for these axes."}
        kin = kinetics(df)
        tp = pick_time(kin["times"], when, kin["t95"], cutoff)
        sub = df[df["timepoint_minutes"] == tp]
        if not (_varies(sub[xk]) and _varies(sub[yk])):
            return {"ok": False, "error": f"{meta.get(eid, {}).get('experiment_name', eid)} does not vary both chosen factors."}
        subs.append(sub)
        names.append(str(meta.get(eid, {}).get("experiment_name") or eid))
    lo_x, hi_x = max(s[xk].min() for s in subs), min(s[xk].max() for s in subs)
    lo_y, hi_y = max(s[yk].min() for s in subs), min(s[yk].max() for s in subs)
    if lo_x >= hi_x or lo_y >= hi_y:
        return {"ok": False, "error": "The two experiments do not overlap in composition, so they cannot be compared directly."}
    sx, sy = _scale(pd.concat([s[xk] for s in subs])), _scale(pd.concat([s[yk] for s in subs]))
    n = 160
    gx = np.logspace(np.log10(lo_x), np.log10(hi_x), n) if sx == "log" else np.linspace(lo_x, hi_x, n)
    gy = np.logspace(np.log10(lo_y), np.log10(hi_y), n) if sy == "log" else np.linspace(lo_y, hi_y, n)
    GX, GY = np.meshgrid(gx, gy)
    surfaces = []
    for s in subs:
        pts = s[[xk, yk, "transmission_pct"]].dropna()
        pts = pts.assign(**{xk: pts[xk].round(6), yk: pts[yk].round(6)}).groupby([xk, yk], as_index=False).mean()
        tx = np.log10(pts[xk]) if sx == "log" else pts[xk].to_numpy(float)
        ty = np.log10(pts[yk]) if sy == "log" else pts[yk].to_numpy(float)
        tgx = np.log10(GX) if sx == "log" else GX
        tgy = np.log10(GY) if sy == "log" else GY
        span_x, span_y = (np.ptp(tx) or 1.0), (np.ptp(ty) or 1.0)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            z = griddata(np.column_stack([(np.asarray(tx, float) - np.min(tx)) / span_x, (np.asarray(ty, float) - np.min(ty)) / span_y]),
                         pts["transmission_pct"].to_numpy(float),
                         ((tgx - np.min(tx)) / span_x, (tgy - np.min(ty)) / span_y), method="linear")
        surfaces.append(gaussian_filter(np.where(np.isnan(z), 100.0, z), sigma=1.0))
    turb_a, turb_b = 100 - surfaces[0], 100 - surfaces[1]
    diff = turb_a - turb_b
    more_a = float((diff > 10).mean() * 100)
    more_b = float((diff < -10).mean() * 100)
    fig = Figure(figsize=(6.4, 5.4))
    ax = fig.subplots()
    shown = ax.contourf(GX, GY, diff, levels=np.linspace(-100, 100, 21), cmap="RdBu_r", vmin=-100, vmax=100)
    ax.contour(GX, GY, surfaces[0], levels=[threshold], colors="black", linewidths=1.6)
    ax.contour(GX, GY, surfaces[1], levels=[threshold], colors="black", linewidths=1.4, linestyles="--")
    ax.set_xscale("log" if sx == "log" else "linear")
    ax.set_yscale("log" if sy == "log" else "linear")
    for axis, lo, hi, scale in ((ax.xaxis, lo_x, hi_x, sx), (ax.yaxis, lo_y, hi_y, sy)):
        axis.set_major_locator(FixedLocator(_nice_ticks(float(lo), float(hi), scale)))
        axis.set_minor_locator(NullLocator())
        axis.set_major_formatter(FuncFormatter(lambda v, _p: f"{v:g}"))
    ax.set_xlabel(factor_label(xk), fontsize=10, style="italic")
    ax.set_ylabel(factor_label(yk), fontsize=10, style="italic")
    ax.set_title(f"{names[0]}  minus  {names[1]}", loc="left", fontsize=11, fontweight="bold", color=INK)
    cbar = fig.colorbar(shown, ax=ax, fraction=0.05, pad=0.03)
    cbar.set_label("Turbidity difference (100 - %T), A minus B", fontsize=9)
    fig.text(0.5, 0.005, f"Red = {names[0]} more turbid; blue = {names[1]} more turbid. Solid line: {names[0]} at {threshold:g} %T; "
             f"dashed: {names[1]}.", ha="center", fontsize=7.5, color=MUTED, wrap=True)
    fig.tight_layout(rect=(0, 0.04, 1, 1))
    summary = (f"Over the shared range, {names[0]} is clearly more turbid (by more than 10 points) over {more_a:.0f}% of the map and "
               f"{names[1]} over {more_b:.0f}%; the rest is within 10 points.")
    return {"ok": True, "image": _png(fig), "summary": summary, "a": names[0], "b": names[1],
            "more_a_pct": round(more_a, 1), "more_b_pct": round(more_b, 1)}


def _pick_kinetics(panels: list[dict], rows: list[dict]) -> list[dict]:
    """At most 8 traces: the strongest, the weakest and the slowest systems."""
    if len(panels) <= 8:
        return panels
    by_rank = sorted(panels, key=lambda p: p["row"]["rank"])
    slow = sorted((p for p in panels if p["kin"]["t95"] is not None), key=lambda p: -p["kin"]["t95"])
    chosen: list[dict] = []
    for p in by_rank[:3] + by_rank[-2:] + slow[:3]:
        if p not in chosen and len(chosen) < 8:
            chosen.append(p)
    return chosen


# --------------------------------------------------------------------------- #
# downloadable Word report
# --------------------------------------------------------------------------- #
METHOD_LINE = ("Automated high-throughput phase mapping: Hamilton STAR liquid handler builds the composition plate; "
               "plate reader measures transmission (%T) at 600 nm over time.")


def build_docx(result: dict, title: str = "", subtitle: str = "", intro: list[tuple[str, str]] | None = None) -> bytes:
    """Word report: summary, phase maps, ranking, dilution curves, kinetics and notes."""
    import datetime as dt

    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Inches, Pt, RGBColor

    ocean, navy = RGBColor(0x4F, 0x7C, 0x94), RGBColor(0x1F, 0x3A, 0x5F)
    doc = Document()
    section = doc.sections[0]
    section.left_margin = section.right_margin = Inches(0.8)
    section.top_margin = section.bottom_margin = Inches(0.7)
    normal = doc.styles["Normal"]
    normal.font.name, normal.font.size = "Calibri", Pt(10)

    def heading(text: str, size: int = 13):
        p = doc.add_paragraph()
        p.paragraph_format.space_before, p.paragraph_format.space_after = Pt(12), Pt(4)
        p.paragraph_format.keep_with_next = True
        run = p.add_run(text)
        run.bold, run.font.size, run.font.color.rgb = True, Pt(size), navy
        pr = p._p.get_or_add_pPr()
        border = OxmlElement("w:pBdr")
        bottom = OxmlElement("w:bottom")
        for k, v in (("w:val", "single"), ("w:sz", "6"), ("w:space", "1"), ("w:color", "8FB0C0")):
            bottom.set(qn(k), v)
        border.append(bottom)
        pr.append(border)
        return p

    def picture(b64: str, caption: str):
        doc.add_picture(io.BytesIO(base64.b64decode(b64)), width=Inches(6.8))
        doc.paragraphs[-1].alignment = WD_ALIGN_PARAGRAPH.CENTER
        cap = doc.add_paragraph()
        run = cap.add_run(caption)
        run.italic, run.font.size, run.font.color.rgb = True, Pt(8.5), RGBColor(0x5F, 0x6B, 0x77)

    head = doc.add_paragraph()
    run = head.add_run(title or "Coacervation phase diagram report")
    run.bold, run.font.size, run.font.color.rgb = True, Pt(20), navy
    sub = doc.add_paragraph()
    run = sub.add_run(subtitle or METHOD_LINE)
    run.font.size, run.font.color.rgb = Pt(9.5), ocean
    meta = doc.add_paragraph()
    run = meta.add_run(f"Generated {dt.date.today().isoformat()} \u00b7 {len(result.get('table', []))} experiments")
    run.font.size, run.font.color.rgb = Pt(9), RGBColor(0x5F, 0x6B, 0x77)

    if intro:
        heading("About this experimental set")
        for label, text in intro:
            p = doc.add_paragraph()
            p.paragraph_format.space_after = Pt(3)
            lead = p.add_run(label + ": ")
            lead.bold, lead.font.color.rgb = True, ocean
            p.add_run(text)

    heading("Summary")
    for item in result.get("summary", []):
        p = doc.add_paragraph()
        p.paragraph_format.space_after = Pt(5)
        lead = p.add_run(item["title"] + ". ")
        lead.bold, lead.font.color.rgb = True, ocean
        p.add_run(item["text"])

    if result.get("map_image"):
        heading("Phase maps")
        picture(result["map_image"], "Transmission over the chosen factors. Black line = clear/turbid threshold; "
                "tag = % of wells precipitated.")

    for item in result.get("map3d_images", []):
        heading(f"3D phase map: {item['title']}")
        picture(item["image"], "One transmission map per level of the third variable, stacked. Black line = clear/turbid "
                "threshold; green = clear, orange/red = turbid.")

    heading("Ranking")
    table_rows = result.get("table", [])
    cols = [("rank", "#"), ("name", "Experiment"), ("surfactant", "Surfactant"), ("polymer", "Polymer"), ("ph", "pH"),
            ("precipitated_pct", "Precip. %"), ("strength", "Strength"), ("mean_t", "Mean %T"), ("t95", "t95 (min)"),
            ("response", "Response"), ("quality", "Run quality")]
    table = doc.add_table(rows=1, cols=len(cols))
    table.style = "Table Grid"
    for i, (_k, label) in enumerate(cols):
        cell = table.rows[0].cells[i]
        cell.text = ""
        run = cell.paragraphs[0].add_run(label)
        run.bold, run.font.size, run.font.color.rgb = True, Pt(8.5), navy
        shade = OxmlElement("w:shd")
        shade.set(qn("w:val"), "clear")
        shade.set(qn("w:fill"), "D6E3EA")
        cell._tc.get_or_add_tcPr().append(shade)
    for row in table_rows:
        cells = table.add_row().cells
        for i, (key, _label) in enumerate(cols):
            value = row.get(key)
            cells[i].text = ""
            run = cells[i].paragraphs[0].add_run("" if value is None else str(value))
            run.font.size = Pt(8.5)
    note = doc.add_paragraph()
    run = note.add_run("Ordered by share of wells precipitated, then strength. Response: Negligible <5%, Limited <25%, "
                       "Moderate <50%, Broad \u226550%.")
    run.italic, run.font.size, run.font.color.rgb = True, Pt(8.5), RGBColor(0x5F, 0x6B, 0x77)

    if result.get("curves_image"):
        heading("Dilution-curve analogues")
        picture(result["curves_image"], "Fixed ratios traced through each map as everything is diluted (left to right).")
    if result.get("kinetics_image"):
        heading("Kinetics")
        picture(result["kinetics_image"], "Plate-average %T over time; dashed lines mark t95.")
    if result.get("performance"):
        linked = result["performance"]
        heading(f"Coacervation vs {linked['metric']}")
        picture(linked["image"], f"Each point is one polymer x surfactant pair (label = surfactant), n = {linked['n']}.")
        for line in linked["lines"]:
            doc.add_paragraph(line, style="List Bullet")
    if result.get("notes"):
        heading("Notes")
        for text in result["notes"]:
            doc.add_paragraph(text, style="List Bullet")

    heading("Method and definitions")
    doc.add_paragraph(METHOD_LINE)
    doc.add_paragraph("A well is precipitated when its transmission is below the threshold (75 %T by default). Strength is "
                      "the mean of 100 minus %T over precipitated wells. t95 is the first read at which the plate-average "
                      "%T reaches 95% of its final value. Maps are interpolated between wells; replicate wells are averaged. "
                      "Run quality (0-100) drops for isolated wells that disagree with all neighbours, unreadable wells, "
                      "too few reads or a plate average still changing.")
    if result.get("settings"):
        heading("Analysis settings")
        for label, text in result["settings"]:
            p = doc.add_paragraph()
            p.paragraph_format.space_after = Pt(1)
            lead = p.add_run(label + ": ")
            lead.bold, lead.font.color.rgb = True, ocean
            p.add_run(text)
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()
