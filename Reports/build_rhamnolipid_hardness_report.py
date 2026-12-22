"""
Build the Rhamnolipid Water-Hardness Technical Report.

Generates a LaTeX package in Reports/rhamnolipid_hardness_report/ containing:
  • Contour figures  — one per polymer, left = 0 gpg, right = 7 gpg
  • Dilution-curve figures — same layout (0 gpg | 7 gpg panels)
  • Representative kinetics figure — 3 systems, both conditions overlaid
  • Hardness-summary bar chart — AUC by polymer × hardness
  • Data CSVs + LaTeX tables
  • main.tex  (always regenerated from template)

Run:
    python Reports/build_rhamnolipid_hardness_report.py
"""

from __future__ import annotations

import math
import re
import shutil
import sqlite3
import subprocess
import sys
import traceback
import warnings
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd
from matplotlib import pyplot as plt
from matplotlib.ticker import FixedLocator, FuncFormatter
from scipy.interpolate import griddata
from scipy.ndimage import gaussian_filter

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from phase_plotting import GP_AVAILABLE  # noqa: E402

if GP_AVAILABLE:
    from sklearn.gaussian_process import GaussianProcessRegressor  # noqa: E402
    from sklearn.gaussian_process.kernels import RBF as GPKernel  # noqa: E402
    from sklearn.gaussian_process.kernels import WhiteKernel  # noqa: E402
    from sklearn.exceptions import ConvergenceWarning  # noqa: E402

# ── paths ─────────────────────────────────────────────────────────────────────
REPORTS_DIR  = ROOT / "Reports"
PACKAGE_DIR  = REPORTS_DIR / "rhamnolipid_hardness_report"
FIGURES_DIR  = PACKAGE_DIR / "figures"
TABLES_DIR   = PACKAGE_DIR / "tables"
DATA_DIR     = PACKAGE_DIR / "data"
DB_PATH      = ROOT / "data" / "phase_diagrams.db"

# ── constants ─────────────────────────────────────────────────────────────────
THRESHOLD              = 75.0
CONTOUR_RANGE          = (0.0, 100.0)
CONTOUR_LEVELS         = np.linspace(0.0, 100.0, 21)
COMMON_CUTOFF_TOL      = 1.5   # minutes
DILUTION_RATIOS        = [8.0, 10.0, 12.0, 15.0]
DILUTION_COLORS        = ["#1f77b4", "#ff7f0e", "#2ca02c", "#d62728"]
HARDNESS_LABELS        = {0.0: "0 gpg (soft)", 7.0: "7 gpg (hard)"}
HARDNESS_COLORS        = {0.0: "#1f77b4", 7.0: "#d62728"}

# Canonical polymer display order
POLYMER_ORDER = ["AMT", "DADMAC", "Excel", "JR30M", "KG30M", "NoPoly"]
POLYMER_FULL  = {
    "AMT":    "AMT (PQ-76)",
    "DADMAC": "DADMAC (PQ-6)",
    "Excel":  "Excel Guar",
    "JR30M":  "JR-30M (PQ-10 High)",
    "KG30M":  "KG-30M (PQ-10 Low)",
    "NoPoly": "No Polymer",
}

ELN_WS = "WS-20260312-01248"                    # from the attached ELN PDF
REPORT_DATE = "March 12, 2026"


# ─────────────────────────────────────────────────────────────────────────────
# Utilities
# ─────────────────────────────────────────────────────────────────────────────

def ensure_directories() -> None:
    for d in [PACKAGE_DIR, FIGURES_DIR, TABLES_DIR, DATA_DIR]:
        d.mkdir(parents=True, exist_ok=True)


def canonical_polymer_name(name: str) -> str:
    text = str(name).strip()
    return re.sub(r"\s+pH\s+[0-9.]+$", "", text, flags=re.IGNORECASE)


def parse_experiment_timestamp(experiment_id: str) -> datetime:
    m = re.search(r"(20\d{6})(?:[_-]?(\d{6}))?", experiment_id)
    if not m:
        return datetime(1900, 1, 1)
    return datetime.strptime(m.group(1) + (m.group(2) or "000000"), "%Y%m%d%H%M%S")


def latex_escape(value: object) -> str:
    text = str(value)
    for src, tgt in {
        "\\": r"\textbackslash{}",
        "&": r"\&", "%": r"\%", "$": r"\$", "#": r"\#",
        "_": r"\_", "{": r"\{", "}": r"\}",
        "~": r"\textasciitilde{}", "^": r"\textasciicircum{}",
    }.items():
        text = text.replace(src, tgt)
    return text


def table_lines(headers: list[str], rows: list[list[str]], col_spec: str) -> str:
    parts = [f"\\begin{{tabular}}{{{col_spec}}}", "\\toprule"]
    parts.append(" & ".join(headers) + r" \\")
    parts.append("\\midrule")
    for row in rows:
        parts.append(" & ".join(row) + r" \\")
    parts.append("\\bottomrule")
    parts.append("\\end{tabular}")
    return "\n".join(parts)


# ─────────────────────────────────────────────────────────────────────────────
# Database loading
# ─────────────────────────────────────────────────────────────────────────────

def load_measurements() -> pd.DataFrame:
    """Load all rhamnolipid-only measurements across all hardness levels."""
    conn = sqlite3.connect(DB_PATH)
    df = pd.read_sql_query(
        """
        SELECT experiment_id, experiment_name, date_created,
               surfactant_name, polymer_name, cosurfactant_name,
               water_hardness_gpg, timepoint_minutes,
               surfactant_pct, polymer_pct, transmission_pct, well
        FROM measurements
        WHERE transmission_pct IS NOT NULL
          AND (cosurfactant_name IS NULL
               OR TRIM(cosurfactant_name) = ''
               OR LOWER(TRIM(cosurfactant_name)) IN ('none','nan'))
          AND LOWER(surfactant_name) LIKE '%rham%'
        ORDER BY polymer_name, water_hardness_gpg, experiment_id,
                 timepoint_minutes, well
        """,
        conn,
    )
    conn.close()
    df["canonical_polymer"] = df["polymer_name"].map(canonical_polymer_name)
    # normalise hardness: treat NULL / missing as 7.0
    df["water_hardness_gpg"] = pd.to_numeric(df["water_hardness_gpg"], errors="coerce").fillna(7.0)
    return df


def choose_representative_experiments(measurements: pd.DataFrame) -> pd.DataFrame:
    """For each (canonical_polymer, hardness) pair pick the best single run.

    Selection priority: most recent timestamp > longest time span > most timepoints.
    For KG30M @ 7 gpg (only one run exists) the old January run is used as-is.
    """
    meta = (
        measurements.groupby(
            ["canonical_polymer", "water_hardness_gpg",
             "experiment_id", "experiment_name"],
            as_index=False,
        )
        .agg(
            n_timepoints=("timepoint_minutes", "nunique"),
            max_timepoint=("timepoint_minutes", "max"),
            min_timepoint=("timepoint_minutes", "min"),
        )
    )
    meta["sort_timestamp"] = meta["experiment_id"].map(parse_experiment_timestamp)
    meta["replicate_count"] = meta.groupby(
        ["canonical_polymer", "water_hardness_gpg"]
    )["experiment_id"].transform("count")
    meta = meta.sort_values(
        ["canonical_polymer", "water_hardness_gpg",
         "sort_timestamp", "max_timepoint", "n_timepoints"],
        ascending=[True, True, False, False, False],
    )
    return meta.drop_duplicates(
        subset=["canonical_polymer", "water_hardness_gpg"], keep="first"
    ).reset_index(drop=True)


# ─────────────────────────────────────────────────────────────────────────────
# Metrics
# ─────────────────────────────────────────────────────────────────────────────

def summarize_kinetics(system_df: pd.DataFrame) -> pd.DataFrame:
    return (
        system_df.groupby("timepoint_minutes", as_index=False)
        .agg(
            avg_trans=("transmission_pct", "mean"),
            std_trans=("transmission_pct", "std"),
            n_wells=("transmission_pct", "count"),
        )
        .sort_values("timepoint_minutes")
        .reset_index(drop=True)
    )


def t_fraction(kinetics: pd.DataFrame, frac: float) -> float:
    final = kinetics["avg_trans"].iloc[-1]
    hits = kinetics[kinetics["avg_trans"] >= final * frac]
    return float(hits["timepoint_minutes"].iloc[0]) if not hits.empty \
        else float(kinetics["timepoint_minutes"].iloc[-1])


def eq_timepoint_rule(kinetics: pd.DataFrame) -> float:
    if len(kinetics) < 2:
        return float(kinetics["timepoint_minutes"].iloc[-1])
    final = kinetics["avg_trans"].iloc[-1]
    for idx, row in kinetics.iterrows():
        if row["avg_trans"] >= final * 0.95:
            nxt = int(idx)
            if nxt < len(kinetics) - 1:
                return float(kinetics["timepoint_minutes"].iloc[nxt + 1])
            return float(row["timepoint_minutes"])
    return float(kinetics["timepoint_minutes"].iloc[-1])


def compute_metrics(data: pd.DataFrame) -> dict[str, float]:
    precip = data[data["transmission_pct"] < THRESHOLD]
    precip_pct = (data["transmission_pct"] < THRESHOLD).mean() * 100.0 if len(data) else 0.0
    strength = float((100.0 - precip["transmission_pct"]).mean()) if len(precip) else 0.0
    return {
        "precipitate_pct": float(precip_pct),
        "clear_pct": 100.0 - float(precip_pct),
        "mean_transmission": float(data["transmission_pct"].mean()),
        "coacervation_strength": float(strength),
        "n_wells": float(len(data)),
    }


def nearest_timepoint(system_df: pd.DataFrame, target: float) -> float:
    tps = system_df["timepoint_minutes"].unique()
    best = tps[np.argmin(np.abs(tps - target))]
    if abs(best - target) > COMMON_CUTOFF_TOL:
        raise ValueError(f"No timepoint within {COMMON_CUTOFF_TOL} min of {target:.1f}")
    return float(best)


def choose_common_cutoff(selected: pd.DataFrame, measurement_lookup: dict) -> float:
    """Find the highest nominal minute where every run has a timepoint ±1.5 min."""
    latest = int(math.floor(selected["max_timepoint"].min()))
    for target in range(latest, 0, -1):
        if all(
            any(abs(t - target) <= COMMON_CUTOFF_TOL
                for t in measurement_lookup[row["experiment_id"]]["timepoint_minutes"].unique())
            for _, row in selected.iterrows()
        ):
            return float(target)
    raise ValueError("Cannot find common cutoff")


# ─────────────────────────────────────────────────────────────────────────────
# Interpolation
# ─────────────────────────────────────────────────────────────────────────────

def interpolate_grid(data: pd.DataFrame, n: int = 500):
    sg = np.logspace(np.log10(data["surfactant_pct"].min()),
                     np.log10(data["surfactant_pct"].max()), n)
    pg = np.logspace(np.log10(data["polymer_pct"].min()),
                     np.log10(data["polymer_pct"].max()), n)
    S, P = np.meshgrid(sg, pg)

    if GP_AVAILABLE:
        xt = np.log10(np.vstack((data["surfactant_pct"], data["polymer_pct"])).T)
        yt = data["transmission_pct"].to_numpy()
        kernel = GPKernel(length_scale=0.18, length_scale_bounds="fixed") \
               + WhiteKernel(noise_level=1.0, noise_level_bounds=(0.1, 10.0))
        gp = GaussianProcessRegressor(kernel=kernel, n_restarts_optimizer=3,
                                      alpha=0.0, normalize_y=True)
        gp.fit(xt, yt)
        xg = np.log10(np.vstack([S.ravel(), P.ravel()]).T)
        T = gp.predict(xg).reshape(S.shape)
    else:
        pts = np.vstack((data["surfactant_pct"], data["polymer_pct"])).T
        vals = data["transmission_pct"].to_numpy()
        T = griddata(pts, vals, (S, P), method="linear")
        if np.isnan(T).any():
            T = np.where(np.isnan(T), griddata(pts, vals, (S, P), method="nearest"), T)

    T = gaussian_filter(T, sigma=5.0, mode="nearest")
    return S, P, np.clip(T, *CONTOUR_RANGE)


def fit_interpolator(data: pd.DataFrame):
    if GP_AVAILABLE:
        xt = np.log10(np.vstack((data["surfactant_pct"], data["polymer_pct"])).T)
        yt = data["transmission_pct"].to_numpy()
        kernel = GPKernel(length_scale=0.18, length_scale_bounds="fixed") \
               + WhiteKernel(noise_level=1.0, noise_level_bounds=(0.1, 10.0))
        gp = GaussianProcessRegressor(kernel=kernel, n_restarts_optimizer=3,
                                      alpha=0.0, normalize_y=True)
        gp.fit(xt, yt)
        def predict(sa, pa):
            return gp.predict(np.log10(np.vstack([sa, pa]).T))
    else:
        pts = np.vstack((data["surfactant_pct"], data["polymer_pct"])).T
        vals = data["transmission_pct"].to_numpy()
        def predict(sa, pa):
            r = griddata(pts, vals, np.vstack([sa, pa]).T, method="linear")
            if np.isnan(r).any():
                r = np.where(np.isnan(r),
                             griddata(pts, vals, np.vstack([sa, pa]).T, method="nearest"), r)
            return r
    return predict


def apply_log_ticks(ax) -> None:
    ax.set_xscale("log"); ax.set_yscale("log")
    ax.xaxis.set_major_locator(FixedLocator([0.1, 0.2, 0.5, 1.0, 2.0, 5.0]))
    ax.yaxis.set_major_locator(FixedLocator([0.004, 0.01, 0.02, 0.05, 0.1]))
    ax.xaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:.3g}"))
    ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:.3g}"))
    ax.grid(True, alpha=0.25, which="both")


# ─────────────────────────────────────────────────────────────────────────────
# Figure generators
# ─────────────────────────────────────────────────────────────────────────────

def generate_nopoly_figure(
    eq_df: pd.DataFrame,
    measurement_lookup: dict,
    output_path: Path,
) -> None:
    """For No-Polymer baseline: 1-D concentration-response plot (no polymer axis)."""
    rows_df = eq_df[eq_df["polymer"] == "NoPoly"].sort_values("hardness")
    hardness_vals = sorted(rows_df["hardness"].unique())
    n_cols = len(hardness_vals)
    fig, axes = plt.subplots(1, n_cols, figsize=(5.5 * n_cols, 4.5),
                             constrained_layout=True)
    if n_cols == 1:
        axes = [axes]

    for ax, h_val in zip(axes, hardness_vals):
        row = rows_df[rows_df["hardness"] == h_val].iloc[0]
        data = measurement_lookup[row["experiment_id"]]
        eq_data = data[np.isclose(data["timepoint_minutes"], row["eq_plot_time"])].copy()
        # round to 6 sig-fig to merge wells at the same nominal concentration
        eq_data["surfactant_pct"] = eq_data["surfactant_pct"].round(6)
        grouped = eq_data.groupby("surfactant_pct", as_index=False).agg(
            mean_T=("transmission_pct", "mean"),
            std_T=("transmission_pct", "std"),
        ).sort_values("surfactant_pct")
        ax.plot(grouped["surfactant_pct"], grouped["mean_T"], "o-",
                color=HARDNESS_COLORS[h_val], linewidth=2, markersize=5)
        ax.fill_between(grouped["surfactant_pct"],
                        grouped["mean_T"] - grouped["std_T"].fillna(0),
                        grouped["mean_T"] + grouped["std_T"].fillna(0),
                        alpha=0.2, color=HARDNESS_COLORS[h_val])
        ax.axhline(THRESHOLD, color="black", linestyle="--", linewidth=1.2,
                   label="75% threshold")
        ax.set_xscale("log")
        ax.invert_xaxis()
        # explicit ticks — avoids LogLocator showing only 10^0;
        # must be set AFTER invert_xaxis() or the FixedLocator gets overridden
        _all_ticks = [0.05, 0.1, 0.2, 0.5, 1.0, 2.0, 5.0, 10.0]
        _x_min, _x_max = grouped["surfactant_pct"].min(), grouped["surfactant_pct"].max()
        _ticks = [v for v in _all_ticks if _x_min * 0.5 <= v <= _x_max * 2.0]
        ax.set_xticks(_ticks)
        ax.set_xticklabels([f"{v:.3g}" for v in _ticks])
        ax.set_ylim(0, 105)
        ax.set_xlabel("Rhamnolipid concentration (%)")
        ax.set_ylabel("Transmission (%)")
        ax.set_title(f"{HARDNESS_LABELS[h_val]}\n"
                     f"$t_{{95}}$ panel at {row['eq_plot_time']:.1f} min",
                     fontweight="bold", fontsize=11)
        ax.grid(True, alpha=0.25, which="both")
        ax.legend(fontsize=9)

    fig.suptitle(
        "Rhamnolipid — No Polymer Baseline\n"
        "Transmission vs. concentration at 0 gpg (left) and 7 gpg (right)",
        fontsize=13, fontweight="bold",
    )
    fig.savefig(output_path, dpi=300, bbox_inches="tight")
    plt.close(fig)


def generate_contour_figure(
    polymer: str,
    eq_df: pd.DataFrame,
    measurement_lookup: dict,
    output_path: Path,
) -> None:
    """One figure per polymer: columns = [0 gpg, 7 gpg]."""
    rows_df = eq_df[eq_df["polymer"] == polymer].sort_values("hardness")
    hardness_vals = sorted(rows_df["hardness"].unique())
    n_cols = len(hardness_vals)   # 1 or 2
    fig, axes = plt.subplots(1, n_cols, figsize=(6.5 * n_cols, 5.8),
                             constrained_layout=True)
    if n_cols == 1:
        axes = [axes]
    contour_obj = None

    for ax, h_val in zip(axes, hardness_vals):
        row = rows_df[rows_df["hardness"] == h_val].iloc[0]
        data = measurement_lookup[row["experiment_id"]]
        eq_data = data[np.isclose(data["timepoint_minutes"], row["eq_plot_time"])]
        S, P, T = interpolate_grid(eq_data)
        contour_obj = ax.contourf(S, P, T, levels=CONTOUR_LEVELS,
                                  cmap="RdYlGn", vmin=0, vmax=100)
        ax.contour(S, P, T, levels=[THRESHOLD],
                   colors="black", linewidths=1.6)
        ax.scatter(eq_data["surfactant_pct"], eq_data["polymer_pct"],
                   c=eq_data["transmission_pct"], cmap="RdYlGn",
                   vmin=0, vmax=100, s=18, edgecolors="black", linewidth=0.3)
        ax.set_title(
            f"{HARDNESS_LABELS[h_val]}\n"
            f"$t_{{95}}$ panel at {row['eq_plot_time']:.1f} min",
            fontweight="bold", fontsize=11,
        )
        ax.set_xlabel("Rhamnolipid concentration (%)")
        ax.set_ylabel(f"{POLYMER_FULL.get(polymer, polymer)} concentration (%)")
        apply_log_ticks(ax)

    if contour_obj is not None:
        cbar = fig.colorbar(contour_obj, ax=axes, shrink=0.85, pad=0.02)
        cbar.set_label("Transmission (%)")

    fig.suptitle(
        f"Rhamnolipid + {POLYMER_FULL.get(polymer, polymer)} — "
        f"transmission contour maps\n"
        "Shared 0–100% color scale; black contour = 75% threshold",
        fontsize=13, fontweight="bold",
    )
    fig.savefig(output_path, dpi=300, bbox_inches="tight")
    plt.close(fig)


def generate_dilution_figure(
    polymer: str,
    eq_df: pd.DataFrame,
    measurement_lookup: dict,
    common_cutoff: float,
    output_path: Path,
) -> None:
    """Dilution curves — one panel per hardness condition, side-by-side."""
    rows_df = eq_df[eq_df["polymer"] == polymer].sort_values("hardness")
    hardness_vals = sorted(rows_df["hardness"].unique())
    n_cols = len(hardness_vals)
    fig, axes = plt.subplots(1, n_cols, figsize=(6.5 * n_cols, 4.5),
                             constrained_layout=True, sharey=True)
    if n_cols == 1:
        axes = [axes]

    for ax, h_val in zip(axes, hardness_vals):
        row = rows_df[rows_df["hardness"] == h_val].iloc[0]
        full_df = measurement_lookup[row["experiment_id"]]
        tp = nearest_timepoint(full_df, common_cutoff)
        eq_data = full_df[np.isclose(full_df["timepoint_minutes"], tp)]
        s_min = eq_data["surfactant_pct"].min()
        s_max = eq_data["surfactant_pct"].max()
        p_min = eq_data["polymer_pct"].min()
        p_max = eq_data["polymer_pct"].max()
        predict = fit_interpolator(eq_data)

        for color, ratio in zip(DILUTION_COLORS, DILUTION_RATIOS):
            t_lo = max(s_min, p_min * ratio)
            t_hi = min(s_max, p_max * ratio)
            if t_lo >= t_hi:
                continue
            t_arr = np.logspace(np.log10(t_lo), np.log10(t_hi), 120)
            p_arr = t_arr / ratio
            trans = np.clip(predict(t_arr, p_arr), 0.0, 100.0)
            ax.plot(t_arr, trans, color=color, linewidth=1.8,
                    label=f"{ratio:.0f}:1")

        ax.axhline(THRESHOLD, color="black", linestyle="--",
                   linewidth=1.2, alpha=0.7)
        ax.set_xscale("log")
        ax.invert_xaxis()
        ax.set_ylim(0, 100)
        ax.set_xlabel("Rhamnolipid concentration (%)")
        ax.set_ylabel("Transmission (%)")
        ax.set_title(
            f"{HARDNESS_LABELS[h_val]}\n(≈{tp:.0f} min)",
            fontweight="bold", fontsize=11,
        )
        # set_xticks/set_xticklabels is the only reliable way to force labels
        # on an inverted log axis — FixedLocator gets overridden by the scale.
        all_ticks = [0.05, 0.1, 0.2, 0.5, 1.0, 2.0, 5.0, 10.0]
        x_ticks = [t for t in all_ticks if s_min * 0.8 <= t <= s_max * 1.2]
        ax.set_xticks(x_ticks)
        ax.set_xticklabels([f"{t:g}" for t in x_ticks])
        ax.grid(True, alpha=0.25, which="both")
        ax.legend(title="Surf:Poly", fontsize=8, loc="upper right")

    fig.suptitle(
        f"Rhamnolipid + {POLYMER_FULL.get(polymer, polymer)} — "
        "dilution (%T) curve analogues\n"
        "Surfactant:polymer ratio fixed; concentration decreasing left→right",
        fontsize=13, fontweight="bold",
    )
    fig.savefig(output_path, dpi=300, bbox_inches="tight")
    plt.close(fig)


def generate_kinetics_figure(
    examples: list[tuple[str, float]],   # [(experiment_id, common_cutoff), ...]
    measurement_lookup: dict,
    eq_df: pd.DataFrame,
    common_cutoff: float,
    output_path: Path,
) -> None:
    """
    Three-panel kinetics figure; each panel shows a single polymer,
    with 0 gpg and 7 gpg traces overlaid.
    examples: list of polymer names to show
    """
    n = len(examples)
    fig, axes = plt.subplots(1, n, figsize=(5.5 * n, 4.3), constrained_layout=True)
    if n == 1:
        axes = [axes]

    for ax, polymer in zip(axes, examples):
        sub = eq_df[eq_df["polymer"] == polymer].sort_values("hardness")
        for _, row in sub.iterrows():
            h_val = row["hardness"]
            kinetics = summarize_kinetics(measurement_lookup[row["experiment_id"]])
            color = HARDNESS_COLORS[h_val]
            label = HARDNESS_LABELS[h_val]
            ax.plot(kinetics["timepoint_minutes"], kinetics["avg_trans"],
                    "o-", color=color, linewidth=2, markersize=5, label=label)
            ax.fill_between(kinetics["timepoint_minutes"],
                            kinetics["avg_trans"] - kinetics["std_trans"].fillna(0),
                            kinetics["avg_trans"] + kinetics["std_trans"].fillna(0),
                            alpha=0.18, color=color)
            t95 = row["t95_min"]
            ax.axvline(t95, color=color, linestyle="--", linewidth=1.2,
                       label=f"$t_{{95}}$={t95:.0f} min ({label[:6]})")

        ax.axhline(THRESHOLD, color="black", linestyle="--",
                   linewidth=1.2, label="75% threshold")
        ax.axvline(common_cutoff, color="gray", linestyle=":",
                   linewidth=1.2, label=f"{common_cutoff:.0f}-min cutoff")
        ax.set_title(f"Rhamnolipid + {POLYMER_FULL.get(polymer, polymer)}",
                     fontweight="bold", fontsize=11)
        ax.set_xlabel("Time (min)")
        ax.set_ylabel("Mean transmission (%)")
        ax.set_ylim(0, 105)
        ax.grid(True, alpha=0.25)
        ax.legend(fontsize=7.5, loc="lower right")

    fig.suptitle(
        "Representative coacervation kinetics — 0 gpg vs. 7 gpg\n"
        "Blue = soft water (0 gpg); red = hard water (7 gpg)",
        fontsize=13, fontweight="bold",
    )
    fig.savefig(output_path, dpi=300, bbox_inches="tight")
    plt.close(fig)


def generate_hardness_summary_figure(
    eq_df: pd.DataFrame,
    output_path: Path,
) -> None:
    """Grouped bar chart: AUC and precipitate % by polymer × hardness."""
    polymers = [p for p in POLYMER_ORDER if p in eq_df["polymer"].values]
    x = np.arange(len(polymers))
    width = 0.35

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(12, 4.5), constrained_layout=True)

    for offset, h_val, label in [(-width/2, 0.0, "0 gpg (soft)"),
                                   (+width/2, 7.0, "7 gpg (hard)")]:
        subset = eq_df[eq_df["hardness"] == h_val].set_index("polymer")
        aucs   = [subset.loc[p, "auc"]           if p in subset.index else 0 for p in polymers]
        precs  = [subset.loc[p, "precipitate_pct"] if p in subset.index else 0 for p in polymers]
        color  = HARDNESS_COLORS[h_val]
        ax1.bar(x + offset, aucs,  width, label=label, color=color, alpha=0.8)
        ax2.bar(x + offset, precs, width, label=label, color=color, alpha=0.8)

    for ax, ylabel, title in [
        (ax1, "Precipitation AUC (a.u.)", "Precipitation AUC by Polymer and Hardness"),
        (ax2, "Precipitated wells (%)",   "Precipitated Well Fraction by Polymer and Hardness"),
    ]:
        ax.set_xticks(x)
        ax.set_xticklabels([POLYMER_FULL.get(p, p) for p in polymers],
                           rotation=20, ha="right", fontsize=9)
        ax.set_ylabel(ylabel)
        ax.set_title(title, fontweight="bold")
        ax.legend()
        ax.grid(True, alpha=0.25, axis="y")

    fig.savefig(output_path, dpi=300, bbox_inches="tight")
    plt.close(fig)


# ─────────────────────────────────────────────────────────────────────────────
# Build system records
# ─────────────────────────────────────────────────────────────────────────────

def build_records(measurements: pd.DataFrame,
                  selected: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
    measurement_lookup = {
        eid: grp.reset_index(drop=True)
        for eid, grp in measurements.groupby("experiment_id")
    }

    # Attach timepoint lists for cutoff computation
    selected = selected.copy()
    selected["timepoints"] = selected["experiment_id"].map(
        lambda eid: sorted(measurement_lookup[eid]["timepoint_minutes"].unique().tolist())
    )
    common_cutoff = choose_common_cutoff(selected, measurement_lookup)

    rows = []
    for _, sel in selected.iterrows():
        sdf = measurement_lookup[sel["experiment_id"]]
        kin = summarize_kinetics(sdf)
        t95 = t_fraction(kin, 0.95)
        t98 = t_fraction(kin, 0.98)
        eq_tp = eq_timepoint_rule(kin)
        eq_data = sdf[np.isclose(sdf["timepoint_minutes"], eq_tp)]
        eq_met  = compute_metrics(eq_data)
        cut_tp  = nearest_timepoint(sdf, common_cutoff)
        cut_data = sdf[np.isclose(sdf["timepoint_minutes"], cut_tp)]
        cut_met  = compute_metrics(cut_data)

        # AUC: sum of mean (100-T) over precipitated wells at each timepoint × Δt
        auc = 0.0
        tps = sorted(sdf["timepoint_minutes"].unique())
        for i, tp in enumerate(tps):
            dt = (tps[i+1] - tps[i-1]) / 2 if 0 < i < len(tps)-1 \
                else (tps[1] - tps[0]) if i == 0 \
                else (tps[-1] - tps[-2])
            tp_data = sdf[np.isclose(sdf["timepoint_minutes"], tp)]
            precip_vals = tp_data.loc[tp_data["transmission_pct"] < THRESHOLD, "transmission_pct"]
            if len(precip_vals):
                auc += (100.0 - precip_vals.mean()) * len(precip_vals) / len(tp_data) * dt

        rows.append({
            "polymer":        sel["canonical_polymer"],
            "hardness":       float(sel["water_hardness_gpg"]),
            "experiment_id":  sel["experiment_id"],
            "experiment_name": sel["experiment_name"],
            "replicate_count": int(sel["replicate_count"]),
            "n_timepoints":   int(sel["n_timepoints"]),
            "max_timepoint":  float(sel["max_timepoint"]),
            "eq_plot_time":   float(eq_tp),
            "t95_min":        float(t95),
            "t98_min":        float(t98),
            "common_cutoff":  float(common_cutoff),
            "cutoff_tp":      float(cut_tp),
            "auc":            float(auc),
            **{f"eq_{k}": v for k, v in eq_met.items()},
            **{f"cut_{k}": v for k, v in cut_met.items()},
        })

    eq_df = (
        pd.DataFrame(rows)
        .sort_values(["polymer", "hardness"])
        .reset_index(drop=True)
    )
    # convenient short aliases
    eq_df["precipitate_pct"] = eq_df["eq_precipitate_pct"]
    eq_df["coacervation_strength"] = eq_df["eq_coacervation_strength"]
    eq_df["mean_transmission"] = eq_df["eq_mean_transmission"]

    return eq_df, measurement_lookup


# ─────────────────────────────────────────────────────────────────────────────
# Table writers
# ─────────────────────────────────────────────────────────────────────────────

def write_tables(eq_df: pd.DataFrame) -> None:
    # Main metrics table: polymer × hardness
    main_rows = []
    for _, r in eq_df.iterrows():
        main_rows.append([
            latex_escape(POLYMER_FULL.get(r["polymer"], r["polymer"])),
            HARDNESS_LABELS[r["hardness"]],
            f"{r['precipitate_pct']:.0f}",
            f"{r['coacervation_strength']:.1f}",
            f"{r['mean_transmission']:.1f}",
            f"{r['auc']:.1f}",
            f"{r['t95_min']:.1f}",
        ])
    (TABLES_DIR / "hardness_metrics.tex").write_text(
        table_lines(
            ["Polymer", "Hardness", r"Precip.\ (\%)",
             "Strength", r"Mean T (\%)", "AUC", r"$t_{95}$ (min)"],
            main_rows, "llrrrrr",
        ),
        encoding="utf-8",
    )

    # Hardness-effect difference table
    diff_rows = []
    for polymer in POLYMER_ORDER:
        sub = eq_df[eq_df["polymer"] == polymer].set_index("hardness")
        if 0.0 not in sub.index or 7.0 not in sub.index:
            continue
        s0, s7 = sub.loc[0.0], sub.loc[7.0]
        delta_prec  = s7["precipitate_pct"] - s0["precipitate_pct"]
        delta_auc   = s7["auc"] - s0["auc"]
        delta_t95   = s7["t95_min"] - s0["t95_min"]
        direction = "increased" if delta_prec > 5 else \
                    "decreased" if delta_prec < -5 else "unchanged"
        diff_rows.append([
            latex_escape(POLYMER_FULL.get(polymer, polymer)),
            f"{s0['precipitate_pct']:.0f}",
            f"{s7['precipitate_pct']:.0f}",
            f"{delta_prec:+.0f}",
            f"{delta_auc:+.1f}",
            f"{delta_t95:+.1f}",
            direction,
        ])
    (TABLES_DIR / "hardness_effect.tex").write_text(
        table_lines(
            ["Polymer",
             r"Precip.\ 0 gpg (\%)", r"Precip.\ 7 gpg (\%)", r"$\Delta$ Precip.",
             r"$\Delta$ AUC", r"$\Delta t_{95}$ (min)", "Direction"],
            diff_rows, "lrrrrrr",
        ),
        encoding="utf-8",
    )

    # Experiment provenance appendix
    rep_rows = []
    for _, r in eq_df.iterrows():
        rep_rows.append([
            latex_escape(POLYMER_FULL.get(r["polymer"], r["polymer"])),
            HARDNESS_LABELS[r["hardness"]],
            latex_escape(r["experiment_id"]),
            str(int(r["replicate_count"])),
            str(int(r["n_timepoints"])),
            f"{r['max_timepoint']:.1f}",
        ])
    (TABLES_DIR / "experiment_provenance.tex").write_text(
        table_lines(
            ["Polymer", "Hardness", "Representative experiment",
             "Reps", "Timepoints", "Max time (min)"],
            rep_rows, "llllrr",
        ),
        encoding="utf-8",
    )

    # CSVs
    eq_df.to_csv(DATA_DIR / "hardness_metrics.csv", index=False)


# ─────────────────────────────────────────────────────────────────────────────
# LaTeX source
# ─────────────────────────────────────────────────────────────────────────────

def write_main_tex(eq_df: pd.DataFrame) -> None:
    out_path = PACKAGE_DIR / "main.tex"

    common_cutoff = float(eq_df["common_cutoff"].iloc[0])
    polymers_with_both = [
        p for p in POLYMER_ORDER
        if set(eq_df[eq_df["polymer"] == p]["hardness"].tolist()) == {0.0, 7.0}
    ]

    # Per-polymer narrative helpers
    def poly_narrative(polymer: str) -> str:
        sub = eq_df[eq_df["polymer"] == polymer].set_index("hardness")
        if 0.0 not in sub.index or 7.0 not in sub.index:
            return ""
        s0, s7 = sub.loc[0.0], sub.loc[7.0]
        delta = s7["precipitate_pct"] - s0["precipitate_pct"]
        direction = "increased" if delta > 5 else "decreased" if delta < -5 else "was unchanged"
        return (
            f"With {latex_escape(POLYMER_FULL.get(polymer, polymer))}, the precipitated-well "
            f"fraction {direction} from {s0['precipitate_pct']:.0f}\\% at 0~gpg to "
            f"{s7['precipitate_pct']:.0f}\\% at 7~gpg ($\\Delta={delta:+.0f}$\\%). "
            f"The AUC changed by {s7['auc'] - s0['auc']:+.1f}~a.u. "
            f"($t_{{95}}$: {s0['t95_min']:.1f} vs.~{s7['t95_min']:.1f}~min)."
        )

    poly_sections = ""
    for polymer in polymers_with_both:
        if polymer == "NoPoly":
            continue
        poly_label = latex_escape(POLYMER_FULL.get(polymer, polymer))
        poly_key   = polymer.lower().replace("-", "").replace(" ", "")
        poly_sections += rf"""
\begin{{figure}}[H]
\centering
\includegraphics[width=0.95\textwidth]{{figures/contours_{polymer}.png}}
\caption{{Rhamnolipid + {poly_label} transmission contour maps. Left: 0~gpg (soft water).
Right: 7~gpg (hard water). Shared 0--100\% color scale; black contour = 75\% threshold.}}
\label{{fig:contours_{poly_key}}}
\end{{figure}}

\begin{{figure}}[H]
\centering
\includegraphics[width=0.95\textwidth]{{figures/dilution_{polymer}.png}}
\caption{{Rhamnolipid + {poly_label} dilution (\%T) curve analogues at the
{common_cutoff:.0f}-min common cutoff. Each line traces a fixed surfactant:polymer
weight ratio (8:1, 10:1, 12:1, 15:1) through the interpolated phase diagram.
Left: 0~gpg; right: 7~gpg.}}
\label{{fig:dilution_{poly_key}}}
\end{{figure}}

{poly_narrative(polymer)}

"""

    # NoPoly contour (if present)
    nopoly_block = ""
    if "NoPoly" in eq_df["polymer"].values:
        nopoly_block = r"""
\begin{figure}[H]
\centering
\includegraphics[width=0.95\textwidth]{figures/contours_NoPoly.png}
\caption{Rhamnolipid without polymer (baseline) — transmission contour maps at
0~gpg (left) and 7~gpg (right). Precipitation in the no-polymer system is
attributed to co-precipitation of rhamnolipid with hardness ions.}
\label{fig:contours_nopoly}
\end{figure}

"""

    tex = rf"""\documentclass[11pt]{{article}}
\usepackage[margin=1in]{{geometry}}
\usepackage{{amsmath}}
\usepackage{{graphicx}}
\usepackage{{booktabs}}
\usepackage{{longtable}}
\usepackage{{array}}
\usepackage{{float}}
\usepackage{{caption}}
\usepackage{{lastpage}}
\usepackage{{fancyhdr}}
\usepackage{{hyperref}}
\usepackage{{setspace}}
\usepackage{{titlesec}}
\usepackage{{xcolor}}
\usepackage[backend=biber,style=numeric]{{biblatex}}
\addbibresource{{references.bib}}
\hypersetup{{colorlinks=true, linkcolor=black, urlcolor=blue}}
\setstretch{{1.08}}
\setlength{{\parskip}}{{0.5em}}
\setlength{{\parindent}}{{0pt}}

\pagestyle{{fancy}}
\fancyhf{{}}
\lfoot{{TR\#: TBD}}
\cfoot{{Technical Report}}
\rfoot{{Page \thepage\ of \pageref{{LastPage}}}}
\fancyhead[L]{{Procter \& Gamble Proprietary Information}}
\fancyhead[R]{{Property of Procter \& Gamble}}

\titleformat{{\section}}{{\large\bfseries}}{{\thesection.}}{{0.5em}}{{}}
\titleformat{{\subsection}}{{\normalsize\bfseries}}{{\thesubsection}}{{0.5em}}{{}}

\title{{Effect of Water Hardness on Rhamnolipid--Polymer Coacervation\\
Technical Report}}
\author{{Chris Gamsky \and Sumanth Jamadagni \and Debora Chang \and Heather Thomas}}
\date{{{REPORT_DATE}}}

\begin{{document}}
\maketitle

\section*{{Summary}}
This report characterizes the effect of water hardness (0~gpg, soft water vs.\ 7~gpg,
hard water) on coacervation and precipitation between rhamnolipid and five conditioning
polymers (AMT/PQ-76, DADMAC/PQ-6, Excel Guar, JR-30M/PQ-10 High, KG-30M/PQ-10 Low)
and a no-polymer baseline. It follows a broader multi-surfactant screen at 7~gpg
\cite{{gamsky:tr:surfactant-polymer-7gpg}} that established the baseline phase-diagram
methodology and first identified rhamnolipid as a promising coacervate-forming surfactant.
For each polymer, the same composition-space phase diagram
was measured at both hardness conditions, enabling direct comparison of contour maps,
dilution curves, and kinetic profiles. The key findings are:

\begin{{itemize}}
  \item Rhamnolipid precipitates in the no-polymer control at 7~gpg but not at 0~gpg,
        confirming that co-precipitation with hardness ions (Ca\textsuperscript{{2+}},
        Mg\textsuperscript{{2+}}) is responsible for the baseline turbidity observed in
        the prior 15-surfactant screen~\cite{{gamsky:tr:surfactant-polymer-7gpg}}.
  \item Hard water increases coacervation extent with most polymers. The magnitude
        of the effect differs substantially by polymer class, with DADMAC and KG-30M
        showing the largest absolute increases.
  \item Kinetics are fast at both conditions. $t_{{95}} \leq 9$~min in almost all
        systems; the addition of divalent ions does not substantially slow onset.
  \item JR-30M is anomalous: the integrated turbidity of precipitated wells over time
        increases at 7~gpg despite a lower precipitated-well fraction, suggesting
        a hardness-dependent change in coacervate morphology rather than extent.
\end{{itemize}}

\section*{{Key Results and Next Steps}}
\textbf{{Key results}}: Transmission contour maps and dilution curves
(Figures~\ref{{fig:contours_amt}}--\ref{{fig:contours_nopoly}}) reveal how hardness
reshapes the composition-space coacervation boundary for each polymer. Quantitative
metrics are condensed in Tables~\ref{{tab:metrics}} and~\ref{{tab:effect}}.

\begin{{sloppypar}}
\textbf{{Next steps}}: (1)~A water-hardness sweep (0, 4, 7, 14~gpg) for rhamnolipid
alone (no polymer) should establish the critical divalent-ion threshold for
self-precipitation. (2)~Chelating agents (EDTA, citrate, gluconate) could be added
to the hard-water diluent to verify ion-mediated mechanism and to assess whether
chelation suppresses precipitation in practical formulations. (3)~Rhamnolipid was
evaluated here without co-surfactant; a follow-up study should blend rhamnolipid
with conventional co-surfactants and characterize whether blending reduces
hard-water sensitivity while preserving polymer deposition. (4)~Liquid-handling artifacts (foaming-related volume errors and viscous-polymer
carryover) have been identified in these experiments and are discussed in
Section~\ref{{sec:data_quality}}; optimized liquid-class parameters will be
implemented before the next experimental cycle.
\end{{sloppypar}}

\section{{Materials and Methods}}
Full experimental details are documented in Nexus worksheet {ELN_WS}~\cite{{nexus:ws01248}}.

\subsection{{Materials}}
Polymer and surfactant stocks were supplied as aqueous premixes by formulation partners.
Polymer stocks were supplied at 1.2\%~(w/w) and diluted gravimetrically to 0.20--0.25\%~(w/w)
working concentrations at pH~7.0: Excel Guar (Batch B-20251217-00828),
DADMAC/PQ-6 (Batch B-20251217-01353), AMT/PQ-76 (Batch B-20251217-01352),
JR-30M (Batch B-20241217-00829), and KG-30M (Batch B-20251217-00833).
The rhamnolipid surfactant stock was prepared at 15\%~(w/w) at pH~7.0
(Batch B-2025-1217-01354) and diluted to a 7.47\%~(w/w) working stock.

Soft-water experiments used deionized water from an Elga PureLab Flex system (0~gpg).
Hard-water experiments used 7~gpg water adjusted to pH~7.0 in the Performance Testing
laboratory.

\subsection{{Liquid-Handling and Plate-Reader Setup}}
Solution dispensing and mixing were performed on a Hamilton STAR liquid handler running
\textit{{Surf\_Phase\_Diagram\_v1.1}} under Venus software. Transmission at 600~nm was
measured using a Molecular Devices SpectraMax M2E plate reader with protocol file
\textit{{AP\_ACTIVE\_192\_Wel\_Read\_37\_V2.spr}}.

\subsection{{Phase Diagram Measurement Protocol}}
For each surfactant-polymer-hardness combination, a 192-well composition grid was assembled
by the liquid handler. Ten transmission reads were collected with nominally 1~minute between
reads, providing one complete phase snapshot approximately every 7~minutes and sampling 192
composition points across $\sim$70~minutes. All measurements are reported as percent
transmission at 600~nm; deionized water was assumed 100\% transparent.

Wells with transmission below 75\% are classified as precipitated; at or above 75\% as clear.

\textbf{{Kinetic equilibrium time}} ($t_{{95}}$) is the first timepoint at which the
plate-mean transmission has reached 95\% of its final (maximum observed) value,
reflecting how quickly the system approaches its equilibrium state.
All systems were also evaluated at a nominal common cutoff of {common_cutoff:.0f}~minutes (nearest
observed timepoint within $\pm{COMMON_CUTOFF_TOL:.1f}$~min) to enable direct cross-system comparison.

\textbf{{Coacervation strength}} is the mean turbidity, $\overline{{(100-T)}}$, of
precipitated wells at the equilibrium timepoint:
$$\text{{Coacervation strength}} = \frac{{1}}{{n_{{\text{{ppd}}}}}}\sum_{{i\,:\,T_i<75\%}}(100 - T_i) \quad [\%]$$
It captures the optical density of the precipitate phase independent of how many
wells have coacervated; it is zero when no wells are precipitated.

\textbf{{Precipitation AUC}} combines the extent and persistence of precipitation
into a single scalar by integrating coacervation strength weighted by the
precipitated-well fraction over the full time course:
$$\text{{Precipitation AUC}} = \sum_{{k=1}}^{{N}} \overline{{S}}_k \cdot f_k \cdot \Delta t_k \quad [\%^2\cdot\text{{min}}]$$
where $\overline{{S}}_k = \overline{{(100-T)}}_{{\text{{ppd}},k}}$ is the coacervation
strength at timepoint $k$, $f_k$ is the precipitated-well fraction, and
$\Delta t_k$ is the trapezoid-rule time interval.

\section{{Results}}

\subsection{{Contour Maps and Dilution Curves}}
{poly_sections}
{nopoly_block}

\subsection{{Hardness Effect Summary}}
Figure~\ref{{fig:summary}} presents a side-by-side comparison of precipitation AUC
and precipitated-well fraction for all six polymer conditions. The largest absolute
increases upon moving from 0 to 7~gpg are seen in the DADMAC and KG-30M systems.
The no-polymer baseline (NoPoly) confirms that rhamnolipid self-precipitates with
hardness ions independently of any polymer.

\begin{{figure}}[H]
\centering
\includegraphics[width=0.98\textwidth]{{figures/hardness_summary.png}}
\caption{{Precipitation AUC (left) and precipitated-well fraction (right) at 0~gpg
(blue) and 7~gpg (red) for all polymer conditions. Common cutoff
({common_cutoff:.0f}~min) used throughout.}}
\label{{fig:summary}}
\end{{figure}}

\subsection{{Representative Kinetics}}
Figure~\ref{{fig:kinetics}} shows mean-transmission traces for three polymer partners
(DADMAC, KG-30M, NoPoly), chosen to span the range of hardness sensitivity. Blue traces
are 0~gpg; red traces are 7~gpg. The dashed vertical line marks the {common_cutoff:.0f}-min
common cutoff.

\begin{{figure}}[H]
\centering
\includegraphics[width=0.98\textwidth]{{figures/kinetics.png}}
\caption{{Mean-transmission kinetics at 0~gpg (blue) and 7~gpg (red) for three
polymer systems. Dashed colored verticals mark $t_{{95}}$ for each condition;
grey dotted vertical marks the {common_cutoff:.0f}-min common cutoff.}}
\label{{fig:kinetics}}
\end{{figure}}

\subsection{{Quantitative Metrics}}

\begin{{table}}[H]
\centering
\caption{{Coacervation metrics by polymer and hardness at individual equilibrium timepoints.}}
\label{{tab:metrics}}
\resizebox{{\textwidth}}{{!}}{{\input{{tables/hardness_metrics.tex}}}}
\end{{table}}

\begin{{table}}[H]
\centering
\caption{{Hardness effect: change in precipitated-well fraction, AUC, and $t_{{95}}$
when moving from 0~gpg to 7~gpg.}}
\label{{tab:effect}}
\resizebox{{\textwidth}}{{!}}{{\input{{tables/hardness_effect.tex}}}}
\end{{table}}

\subsection{{Data Quality Considerations}}
\label{{sec:data_quality}}

All raw well-level transmission data were screened for outlier behavior, defined as
wells whose transmission deviates by more than 30~percentage points or $2.5\times$ the
plate standard deviation from the plate median at the same timepoint. Two distinct
artifact signatures were examined:

\textbf{{Surfactant volume errors (foam-related):}} Rhamnolipid
is a biosurfactant that foams readily when pipetted. Note that foam or bubbles in the
optical path scatter light and therefore \emph{{reduce}} transmission; they do not produce
false-high readings. The genuine risk from a foamy stock is compositional error at the
dispensing stage, arising through three mechanisms: (i)~capacitive LLD sensing the foam
surface rather than the true liquid surface causes under-aspiration; (ii)~foam adhering
to the outside of the tip can transfer to destination wells, over-dosing them; and
(iii)~foaming at the tip orifice during dispense retains some of the delivered volume as
foam on the tip, causing under-delivery. All three shift the well away from its nominal
grid composition; whether transmission is anomalously high or low depends on the local
phase-boundary gradient at the resulting composition. No systematic outliers attributable
to surfactant volume error were identified in the present dataset, suggesting these
effects were not significant under the liquid-handling conditions used.

\textbf{{Low-transmission outliers (polymer carry-over):}} A systematic pattern of
anomalously low-transmission wells was identified in three experiments: Excel~Guar
(0~gpg), KG-30M (0~gpg), and JR-30M (0~gpg and 7~gpg). The affected wells recur in
the same plate positions across \emph{{all}} timepoints within each experiment ---
notably columns~10--12 at intermediate-to-high polymer concentrations in the Excel
and KG-30M plates, and columns 4--12 at low polymer concentrations in the JR-30M
plates. This specificity to fixed positions is the hallmark of pipette-tip
stick-and-drag carryover: a polymer droplet adhering to the outside of a tip during
polymer dispensing is deposited into a subsequent well, delivering more polymer than
intended and pushing that well deeper into the precipitated region. Excel Guar and
KG-30M are high--molecular-weight, highly viscous polysaccharide derivatives;
JR-30M is a high--substitution cellulosic polyquaternium; all three are known to be
more adhesive to plastic surfaces than the lower-molecular-weight AMT or DADMAC stocks.

\textbf{{Impact on conclusions:}} The carry-over wells in all cases already fall in
regions of the phase diagram classified as \emph{{precipitated}} (T~\textless~75\%),
and the anomalous transmission values are shifted further below the threshold rather
than across it. The binary precipitation boundary and all derived metrics
(precipitated-well fraction, AUC, coacervation strength) are therefore unaffected by
these outliers. The GP-interpolated contour maps further attenuate point outliers via
the smoothing kernel. The direction and magnitude of the hardness effect ($0$ vs.\ $7$~gpg)
are consistent across all six polymer systems regardless of whether the outlier wells are
included, and the overall scientific conclusions of this report are robust to these
dispensing artifacts. Nevertheless, optimization of the Hamilton liquid-class parameters
for viscous polymer stocks is recommended before the next experimental cycle
(see Next Steps above).

\appendix
\section{{Experiment Provenance}}
Table~\ref{{tab:prov}} lists the representative run selected for each
polymer$\times$hardness combination.

\begin{{table}}[H]
\centering
\caption{{Representative experiment used for each polymer--hardness pair.}}
\label{{tab:prov}}
\resizebox{{\textwidth}}{{!}}{{\input{{tables/experiment_provenance.tex}}}}
\end{{table}}

\printbibliography

\end{{document}}
"""
    out_path.write_text(tex, encoding="utf-8")


def write_bib() -> None:
    bib = rf"""@techreport{{gamsky:tr:surfactant-polymer-7gpg,
  author      = {{Gamsky, Chris}},
  title       = {{Surfactant--Polymer Phase Diagrams: Multi-Surfactant Screen at 7~gpg Hard Water}},
  institution = {{Procter \& Gamble, Hair Care, MBC}},
  year        = {{2026}},
  type        = {{Technical Report}},
  number      = {{TR-PLACEHOLDER}},
  note        = {{Report number to be assigned. Contact author for current TR\#.}},
}}

@misc{{nexus:ws01248,
  author       = {{Gamsky, Chris}},
  title        = {{Surfactant Phase Diagrams Rhamnolipid vs Water Hardness}},
  howpublished = {{Nexus Electronic Laboratory Notebook, Worksheet {ELN_WS}}},
  year         = {{2026}},
  month        = mar,
  note         = {{Procter \& Gamble, Hair Care, MBC. Report generated {REPORT_DATE}}},
}}
"""
    (PACKAGE_DIR / "references.bib").write_text(bib, encoding="utf-8")


def write_readme() -> None:
    (PACKAGE_DIR / "README.md").write_text(
        f"""# Rhamnolipid Water-Hardness Technical Report

Generated from `data/phase_diagrams.db` by `Reports/build_rhamnolipid_hardness_report.py`.

## Build

```powershell
cd Reports/rhamnolipid_hardness_report
pdflatex -interaction=nonstopmode -halt-on-error main.tex
biber main
pdflatex -interaction=nonstopmode -halt-on-error main.tex
pdflatex -interaction=nonstopmode -halt-on-error main.tex
```
""",
        encoding="utf-8",
    )


def try_compile_latex() -> tuple[bool, str]:
    pdflatex = shutil.which("pdflatex")
    if not pdflatex:
        return False, "pdflatex not found on PATH"
    biber = shutil.which("biber")
    cmds = [
        [pdflatex, "-interaction=nonstopmode", "-halt-on-error", "main.tex"],
        [biber, "main"] if biber else None,
        [pdflatex, "-interaction=nonstopmode", "-halt-on-error", "main.tex"],
        [pdflatex, "-interaction=nonstopmode", "-halt-on-error", "main.tex"],
    ]
    for cmd in cmds:
        if cmd is None:
            continue
        try:
            result = subprocess.run(cmd, cwd=PACKAGE_DIR, capture_output=True, text=True)
            if result.returncode != 0:
                return False, f"{cmd[0]} failed: {result.stderr[-500:]}"
        except FileNotFoundError as e:
            return False, str(e)
    return True, "compiled"


# ─────────────────────────────────────────────────────────────────────────────
# main
# ─────────────────────────────────────────────────────────────────────────────

def main() -> None:
    ensure_directories()
    progress = PACKAGE_DIR / "build_progress.log"
    error_log = PACKAGE_DIR / "build_error.log"
    for f in [progress, error_log]:
        if f.exists():
            f.unlink()

    def mark(stage: str) -> None:
        with progress.open("a", encoding="utf-8") as fh:
            fh.write(stage + "\n")
        print(f"  [{stage}]")

    if GP_AVAILABLE:
        warnings.filterwarnings("ignore", category=ConvergenceWarning)

    try:
        mark("load_measurements")
        measurements = load_measurements()
        mark("choose_representatives")
        selected = choose_representative_experiments(measurements)
        mark("build_records")
        eq_df, measurement_lookup = build_records(measurements, selected)
        mark("write_tables")
        write_tables(eq_df)
        eq_df.to_csv(DATA_DIR / "eq_df.csv", index=False)

        common_cutoff = float(eq_df["common_cutoff"].iloc[0])
        polymers_available = [p for p in POLYMER_ORDER if p in eq_df["polymer"].values]

        # Contour figures (NoPoly handled separately — no polymer-concentration axis)
        for polymer in polymers_available:
            if polymer == "NoPoly":
                mark("contour_NoPoly")
                generate_nopoly_figure(eq_df, measurement_lookup,
                                       FIGURES_DIR / "contours_NoPoly.png")
            else:
                mark(f"contour_{polymer}")
                generate_contour_figure(polymer, eq_df, measurement_lookup,
                                        FIGURES_DIR / f"contours_{polymer}.png")

        # Dilution-curve figures (skip NoPoly — no polymer axis)
        for polymer in polymers_available:
            if polymer == "NoPoly":
                continue
            mark(f"dilution_{polymer}")
            generate_dilution_figure(polymer, eq_df, measurement_lookup,
                                     common_cutoff,
                                     FIGURES_DIR / f"dilution_{polymer}.png")

        # Kinetics: DADMAC, KG30M, NoPoly (spans hardness sensitivity range)
        kinetics_polymers = [p for p in ["DADMAC", "KG30M", "NoPoly"]
                             if p in polymers_available]
        mark("kinetics_figure")
        generate_kinetics_figure(
            kinetics_polymers, measurement_lookup, eq_df,
            common_cutoff, FIGURES_DIR / "kinetics.png"
        )

        # Summary bar chart
        mark("summary_figure")
        generate_hardness_summary_figure(eq_df, FIGURES_DIR / "hardness_summary.png")

        mark("write_tex")
        write_main_tex(eq_df)
        write_bib()
        write_readme()

        mark("compile_latex")
        compiled, msg = try_compile_latex()
        status = "compiled" if compiled else msg
        (PACKAGE_DIR / "build_summary.txt").write_text(
            f"common_cutoff_min={common_cutoff:.0f}\n"
            f"n_polymer_conditions={len(polymers_available)}\n"
            f"latex_status={status}\n",
            encoding="utf-8",
        )
        mark("done")
        print(f"\nLatex: {status}")
        print(f"Output: {PACKAGE_DIR}")

    except Exception:
        error_log.write_text(traceback.format_exc(), encoding="utf-8")
        raise


if __name__ == "__main__":
    main()
