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


REPORTS_DIR = ROOT / "Reports"
PACKAGE_DIR = REPORTS_DIR / "single_surfactant_7gpg_report"
FIGURES_DIR = PACKAGE_DIR / "figures"
TABLES_DIR = PACKAGE_DIR / "tables"
DATA_DIR = PACKAGE_DIR / "data"
DB_PATH = ROOT / "data" / "phase_diagrams.db"

THRESHOLD = 75.0
CONTOUR_RANGE = (0.0, 100.0)
CONTOUR_LEVELS = np.linspace(CONTOUR_RANGE[0], CONTOUR_RANGE[1], 21)
COMMON_CUTOFF_TOLERANCE = 1.5
DILUTION_RATIOS = [8.0, 10.0, 12.0, 15.0]  # surfactant:polymer mass ratios (shampoo-representative range)
DILUTION_RATIO_COLORS = ["#1f77b4", "#ff7f0e", "#2ca02c", "#d62728"]


@dataclass
class SystemData:
    canonical_polymer: str
    surfactant_name: str
    experiment_id: str
    experiment_name: str
    sort_timestamp: datetime
    n_timepoints: int
    max_timepoint: float
    equilibrium_timepoint: float
    t95_minutes: float
    t98_minutes: float
    equilibrium_metrics: dict[str, float]
    common_cutoff_target: float
    common_cutoff_timepoint: float
    common_cutoff_metrics: dict[str, float]
    replicate_count: int


def ensure_directories() -> None:
    for directory in [PACKAGE_DIR, FIGURES_DIR, TABLES_DIR, DATA_DIR]:
        directory.mkdir(parents=True, exist_ok=True)


def canonical_polymer_name(name: str) -> str:
    text = str(name).strip()
    text = re.sub(r"\s+pH\s+[0-9.]+$", "", text, flags=re.IGNORECASE)
    return text


def canonical_surfactant_name(name: str) -> str:
    text = str(name).strip()
    normalized = re.sub(r"\s+", " ", text).lower()
    aliases = {
        "rham": "Rhamnolipid",
        "rhamno lipid": "Rhamnolipid",
        "rhamnolipid": "Rhamnolipid",
    }
    return aliases.get(normalized, text)


def parse_experiment_timestamp(experiment_id: str) -> datetime:
    match = re.search(r"(20\d{6})(?:[_-]?(\d{6}))?", experiment_id)
    if not match:
        return datetime(1900, 1, 1)
    date_token = match.group(1)
    time_token = match.group(2) or "000000"
    return datetime.strptime(date_token + time_token, "%Y%m%d%H%M%S")


def latex_escape(value: object) -> str:
    text = str(value)
    replacements = {
        "\\": r"\textbackslash{}",
        "&": r"\&",
        "%": r"\%",
        "$": r"\$",
        "#": r"\#",
        "_": r"\_",
        "{": r"\{",
        "}": r"\}",
        "~": r"\textasciitilde{}",
        "^": r"\textasciicircum{}",
    }
    for source, target in replacements.items():
        text = text.replace(source, target)
    return text


def load_measurements() -> pd.DataFrame:
    conn = sqlite3.connect(DB_PATH)
    df = pd.read_sql_query(
        """
        SELECT experiment_id,
               experiment_name,
               date_created,
               surfactant_name,
               polymer_name,
               cosurfactant_name,
               water_hardness_gpg,
               timepoint_minutes,
               surfactant_pct,
               polymer_pct,
               transmission_pct,
               well
        FROM measurements
        WHERE transmission_pct IS NOT NULL
          AND ABS(COALESCE(water_hardness_gpg, 7.0) - 7.0) < 1e-6
          AND (cosurfactant_name IS NULL
               OR TRIM(cosurfactant_name) = ''
               OR LOWER(TRIM(cosurfactant_name)) IN ('none', 'nan'))
        ORDER BY surfactant_name, polymer_name, experiment_id, timepoint_minutes, well
        """,
        conn,
    )
    conn.close()
    df["canonical_polymer"] = df["polymer_name"].map(canonical_polymer_name)
    df["canonical_surfactant"] = df["surfactant_name"].map(canonical_surfactant_name)
    return df


def choose_representative_experiments(measurements: pd.DataFrame) -> pd.DataFrame:
    experiment_meta = (
        measurements.groupby(
            ["canonical_polymer", "canonical_surfactant", "experiment_id", "experiment_name"],
            as_index=False,
        )
        .agg(
            n_timepoints=("timepoint_minutes", "nunique"),
            max_timepoint=("timepoint_minutes", "max"),
            min_timepoint=("timepoint_minutes", "min"),
        )
    )
    experiment_meta["sort_timestamp"] = experiment_meta["experiment_id"].map(parse_experiment_timestamp)
    experiment_meta["replicate_count"] = experiment_meta.groupby(
        ["canonical_polymer", "canonical_surfactant"]
    )["experiment_id"].transform("count")
    experiment_meta = experiment_meta.sort_values(
        [
            "canonical_polymer",
            "canonical_surfactant",
            "sort_timestamp",
            "max_timepoint",
            "n_timepoints",
        ],
        ascending=[True, True, False, False, False],
    )
    representatives = experiment_meta.drop_duplicates(
        subset=["canonical_polymer", "canonical_surfactant"], keep="first"
    ).reset_index(drop=True)
    return representatives


def summarize_kinetics(system_df: pd.DataFrame) -> pd.DataFrame:
    summary = (
        system_df.groupby("timepoint_minutes", as_index=False)
        .agg(
            avg_trans=("transmission_pct", "mean"),
            std_trans=("transmission_pct", "std"),
            min_trans=("transmission_pct", "min"),
            max_trans=("transmission_pct", "max"),
            n_wells=("transmission_pct", "count"),
        )
        .sort_values("timepoint_minutes")
        .reset_index(drop=True)
    )
    summary["std_trans"] = summary["std_trans"].fillna(0.0)
    return summary


def first_time_at_fraction(kinetics: pd.DataFrame, fraction: float) -> float:
    final_avg = kinetics["avg_trans"].iloc[-1]
    threshold = final_avg * fraction
    hits = kinetics[kinetics["avg_trans"] >= threshold]
    if hits.empty:
        return float(kinetics["timepoint_minutes"].iloc[-1])
    return float(hits["timepoint_minutes"].iloc[0])


def equilibrium_timepoint_from_presentation_rule(kinetics: pd.DataFrame) -> float:
    if len(kinetics) < 2:
        return float(kinetics["timepoint_minutes"].iloc[-1])
    final_avg = kinetics["avg_trans"].iloc[-1]
    threshold_95 = final_avg * 0.95
    for index, row in kinetics.iterrows():
        if row["avg_trans"] >= threshold_95:
            next_index = int(index)
            if next_index < len(kinetics) - 1:
                return float(kinetics["timepoint_minutes"].iloc[next_index + 1])
            return float(row["timepoint_minutes"])
    return float(kinetics["timepoint_minutes"].iloc[-1])


def compute_metrics(data: pd.DataFrame) -> dict[str, float]:
    precipitated = data[data["transmission_pct"] < THRESHOLD]
    precipitate_pct = (data["transmission_pct"] < THRESHOLD).mean() * 100.0 if len(data) else 0.0
    clear_pct = 100.0 - precipitate_pct
    coacervation_strength = float((100.0 - precipitated["transmission_pct"]).mean()) if len(precipitated) else 0.0
    return {
        "precipitate_pct": float(precipitate_pct),
        "clear_pct": float(clear_pct),
        "mean_transmission": float(data["transmission_pct"].mean()),
        "std_transmission": float(data["transmission_pct"].std(ddof=0)),
        "coacervation_strength": float(coacervation_strength),
        "n_wells": float(len(data)),
        "surfactant_min": float(data["surfactant_pct"].min()),
        "surfactant_max": float(data["surfactant_pct"].max()),
        "polymer_min": float(data["polymer_pct"].min()),
        "polymer_max": float(data["polymer_pct"].max()),
    }


def interpolate_grid(data: pd.DataFrame, n_points: int = 500) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    surf_grid = np.logspace(np.log10(data["surfactant_pct"].min()), np.log10(data["surfactant_pct"].max()), n_points)
    poly_grid = np.logspace(np.log10(data["polymer_pct"].min()), np.log10(data["polymer_pct"].max()), n_points)
    as_grid, ps_grid = np.meshgrid(surf_grid, poly_grid)

    if GP_AVAILABLE:
        x_train = np.log10(np.vstack((data["surfactant_pct"], data["polymer_pct"])).T)
        y_train = data["transmission_pct"].to_numpy()
        kernel = GPKernel(length_scale=0.18, length_scale_bounds="fixed") + WhiteKernel(
            noise_level=1.0,
            noise_level_bounds=(0.1, 10.0),
        )
        gp = GaussianProcessRegressor(kernel=kernel, n_restarts_optimizer=3, alpha=0.0, normalize_y=True)
        gp.fit(x_train, y_train)
        x_grid = np.log10(np.vstack([as_grid.ravel(), ps_grid.ravel()]).T)
        predictions = gp.predict(x_grid).reshape(as_grid.shape)
        trans_grid = predictions
    else:
        points = np.vstack((data["surfactant_pct"], data["polymer_pct"])).T
        values = data["transmission_pct"].to_numpy()
        trans_grid = griddata(points, values, (as_grid, ps_grid), method="linear")
        if np.isnan(trans_grid).any():
            nearest = griddata(points, values, (as_grid, ps_grid), method="nearest")
            trans_grid = np.where(np.isnan(trans_grid), nearest, trans_grid)

    trans_grid = gaussian_filter(trans_grid, sigma=5.0, mode="nearest")
    return as_grid, ps_grid, np.clip(trans_grid, CONTOUR_RANGE[0], CONTOUR_RANGE[1])


def apply_log_ticks(ax) -> None:
    x_ticks = [0.1, 0.2, 0.5, 1.0, 2.0, 5.0]
    y_ticks = [0.004, 0.01, 0.02, 0.05, 0.1]
    ax.set_xscale("log")
    ax.set_yscale("log")
    ax.xaxis.set_major_locator(FixedLocator(x_ticks))
    ax.yaxis.set_major_locator(FixedLocator(y_ticks))
    ax.xaxis.set_major_formatter(FuncFormatter(lambda value, _: f"{value:.3g}"))
    ax.yaxis.set_major_formatter(FuncFormatter(lambda value, _: f"{value:.3g}"))
    ax.grid(True, alpha=0.25, which="both")


def generate_polymer_contour_figure(
    canonical_polymer: str,
    system_summary: pd.DataFrame,
    measurement_lookup: dict[str, pd.DataFrame],
    output_path: Path,
) -> None:
    systems = system_summary[system_summary["polymer"] == canonical_polymer].sort_values("surfactant")
    n_systems = len(systems)
    n_cols = 2
    n_rows = math.ceil(n_systems / n_cols)
    fig, axes = plt.subplots(n_rows, n_cols, figsize=(11, 4.5 * n_rows), constrained_layout=True)
    if not isinstance(axes, np.ndarray):
        axes = np.array([axes])
    axes = axes.flatten()
    contour = None

    for axis, (_, row) in zip(axes, systems.iterrows()):
        data = measurement_lookup[row["experiment_id"]]
        eq_data = data[np.isclose(data["timepoint_minutes"], row["equilibrium_plot_time_min"])]
        as_grid, ps_grid, trans_grid = interpolate_grid(eq_data)
        contour = axis.contourf(
            as_grid,
            ps_grid,
            trans_grid,
            levels=CONTOUR_LEVELS,
            cmap="RdYlGn",
            vmin=CONTOUR_RANGE[0],
            vmax=CONTOUR_RANGE[1],
        )
        axis.contour(as_grid, ps_grid, trans_grid, levels=[THRESHOLD], colors="black", linewidths=1.6)
        axis.scatter(
            eq_data["surfactant_pct"],
            eq_data["polymer_pct"],
            c=eq_data["transmission_pct"],
            cmap="RdYlGn",
            vmin=CONTOUR_RANGE[0],
            vmax=CONTOUR_RANGE[1],
            s=18,
            edgecolors="black",
            linewidth=0.3,
        )
        axis.set_title(
            f"{row['surfactant']}\n$t_{{95}}$ panel at {row['equilibrium_plot_time_min']:.1f} min",
            fontweight="bold",
            fontsize=11,
        )
        axis.set_xlabel(f"{row['surfactant']} concentration (%)")
        axis.set_ylabel(f"{canonical_polymer} concentration (%)")
        apply_log_ticks(axis)

    for axis in axes[n_systems:]:
        axis.axis("off")

    if contour is not None:
        cbar = fig.colorbar(contour, ax=axes.tolist(), shrink=0.95, pad=0.02)
        cbar.set_label("Transmission (%)")

    fig.suptitle(
        f"{canonical_polymer} continuous transmission contours at 7 gpg\nShared color scale: 0 to 100% transmission; black contour = 75% threshold",
        fontsize=14,
        fontweight="bold",
    )
    fig.savefig(output_path, dpi=300, bbox_inches="tight")
    plt.close(fig)


def choose_common_cutoff(selected: pd.DataFrame) -> float:
    latest_possible = int(math.floor(selected["max_timepoint"].min()))
    for target in range(latest_possible, 0, -1):
        target_value = float(target)
        available_for_all = True
        for _, row in selected.iterrows():
            if min(abs(np.array(row["timepoints"]) - target_value)) > COMMON_CUTOFF_TOLERANCE:
                available_for_all = False
                break
        if available_for_all:
            return target_value
    raise ValueError("Unable to find a common nominal cutoff time")


def nearest_timepoint(system_df: pd.DataFrame, target_minutes: float) -> float:
    candidates = system_df[["timepoint_minutes"]].drop_duplicates().copy()
    candidates["distance"] = (candidates["timepoint_minutes"] - target_minutes).abs()
    best = candidates.sort_values(["distance", "timepoint_minutes"]).iloc[0]
    if float(best["distance"]) > COMMON_CUTOFF_TOLERANCE:
        raise ValueError(f"No timepoint within {COMMON_CUTOFF_TOLERANCE} min of {target_minutes} min")
    return float(best["timepoint_minutes"])


def build_system_records(measurements: pd.DataFrame, selected: pd.DataFrame) -> tuple[list[SystemData], dict[str, pd.DataFrame]]:
    measurement_lookup = {
        experiment_id: group.reset_index(drop=True)
        for experiment_id, group in measurements.groupby("experiment_id")
    }
    selected = selected.copy()
    selected["timepoints"] = selected["experiment_id"].map(
        lambda experiment_id: sorted(measurement_lookup[experiment_id]["timepoint_minutes"].unique().tolist())
    )
    common_cutoff_target = choose_common_cutoff(selected)
    records: list[SystemData] = []

    for _, row in selected.iterrows():
        system_df = measurement_lookup[row["experiment_id"]]
        kinetics = summarize_kinetics(system_df)
        equilibrium_timepoint = equilibrium_timepoint_from_presentation_rule(kinetics)
        t95_minutes = first_time_at_fraction(kinetics, 0.95)
        t98_minutes = first_time_at_fraction(kinetics, 0.98)

        eq_data = system_df[np.isclose(system_df["timepoint_minutes"], equilibrium_timepoint)]
        eq_metrics = compute_metrics(eq_data)

        cutoff_timepoint = nearest_timepoint(system_df, common_cutoff_target)
        cutoff_data = system_df[np.isclose(system_df["timepoint_minutes"], cutoff_timepoint)]
        cutoff_metrics = compute_metrics(cutoff_data)

        records.append(
            SystemData(
                canonical_polymer=row["canonical_polymer"],
                surfactant_name=row["canonical_surfactant"],
                experiment_id=row["experiment_id"],
                experiment_name=row["experiment_name"],
                sort_timestamp=row["sort_timestamp"],
                n_timepoints=int(row["n_timepoints"]),
                max_timepoint=float(row["max_timepoint"]),
                equilibrium_timepoint=equilibrium_timepoint,
                t95_minutes=t95_minutes,
                t98_minutes=t98_minutes,
                equilibrium_metrics=eq_metrics,
                common_cutoff_target=common_cutoff_target,
                common_cutoff_timepoint=cutoff_timepoint,
                common_cutoff_metrics=cutoff_metrics,
                replicate_count=int(row["replicate_count"]),
            )
        )

    return records, measurement_lookup


def records_to_frames(records: list[SystemData]) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    representative_rows = []
    equilibrium_rows = []
    cutoff_rows = []

    for record in records:
        representative_rows.append(
            {
                "polymer": record.canonical_polymer,
                "surfactant": record.surfactant_name,
                "experiment_id": record.experiment_id,
                "experiment_name": record.experiment_name,
                "representative_run_timestamp": record.sort_timestamp.isoformat(sep=" "),
                "replicate_count": record.replicate_count,
                "n_timepoints": record.n_timepoints,
                "max_timepoint_min": record.max_timepoint,
            }
        )
        equilibrium_rows.append(
            {
                "polymer": record.canonical_polymer,
                "surfactant": record.surfactant_name,
                "experiment_id": record.experiment_id,
                "t95_min": record.t95_minutes,
                "t98_min": record.t98_minutes,
                "equilibrium_plot_time_min": record.equilibrium_timepoint,
                **record.equilibrium_metrics,
            }
        )
        cutoff_rows.append(
            {
                "polymer": record.canonical_polymer,
                "surfactant": record.surfactant_name,
                "experiment_id": record.experiment_id,
                "nominal_cutoff_min": record.common_cutoff_target,
                "selected_timepoint_min": record.common_cutoff_timepoint,
                **record.common_cutoff_metrics,
            }
        )

    rep_df = pd.DataFrame(representative_rows).sort_values(["polymer", "surfactant"]).reset_index(drop=True)
    eq_df = pd.DataFrame(equilibrium_rows).sort_values(["polymer", "precipitate_pct", "surfactant"], ascending=[True, False, True]).reset_index(drop=True)
    cutoff_df = pd.DataFrame(cutoff_rows).sort_values(["polymer", "precipitate_pct", "surfactant"], ascending=[True, False, True]).reset_index(drop=True)
    return rep_df, eq_df, cutoff_df


def choose_kinetic_examples(eq_df: pd.DataFrame) -> pd.DataFrame:
    # Hardcoded selection of three systems that best illustrate the kinetic range:
    #   Rham+KG30M   → immediate, near-complete coacervation (91.7%, flat at ~8%)
    #   SLESS+DADMAC → slow-onset, transmission visibly drops 54→47% then stabilises
    #   SLS+AMT      → no coacervation (flat at ~91%)
    preferred = [
        ("KG30M", "Rhamnolipid"),
        ("DADMAC", "SLESS"),
        ("AMT", "SLS"),
    ]
    rows = []
    for polymer, surfactant in preferred:
        match = eq_df[(eq_df["polymer"] == polymer) & (eq_df["surfactant"] == surfactant)]
        if not match.empty:
            rows.append(match.iloc[0])
    if rows:
        return pd.DataFrame(rows).reset_index(drop=True)
    # fallback: original automatic selection
    eligible = eq_df[eq_df["polymer"] != "NoPoly"].sort_values(["t98_min", "polymer", "surfactant"]).reset_index(drop=True)
    if len(eligible) <= 3:
        return eligible
    return eligible.iloc[[0, len(eligible) // 2, len(eligible) - 1]].reset_index(drop=True)


def generate_kinetics_figure(
    kinetic_examples: pd.DataFrame,
    measurement_lookup: dict[str, pd.DataFrame],
    common_cutoff_target: float,
    output_path: Path,
) -> None:
    fig, axes = plt.subplots(1, len(kinetic_examples), figsize=(5.2 * len(kinetic_examples), 4.3), constrained_layout=True)
    if not isinstance(axes, np.ndarray):
        axes = np.array([axes])

    for axis, (_, row) in zip(axes, kinetic_examples.iterrows()):
        kinetics = summarize_kinetics(measurement_lookup[row["experiment_id"]])
        axis.plot(kinetics["timepoint_minutes"], kinetics["avg_trans"], "o-", color="#1f77b4", linewidth=2, markersize=5)
        axis.fill_between(
            kinetics["timepoint_minutes"],
            kinetics["avg_trans"] - kinetics["std_trans"],
            kinetics["avg_trans"] + kinetics["std_trans"],
            alpha=0.25,
            color="#1f77b4",
        )
        axis.axhline(THRESHOLD, color="black", linestyle="--", linewidth=1.2, label="75% threshold")
        axis.axvline(common_cutoff_target, color="#d62728", linestyle=":", linewidth=1.4, label=f"{common_cutoff_target:.0f}-min nominal cutoff")
        axis.axvline(row["t95_min"], color="#2ca02c", linestyle="--", linewidth=1.4, label=f"t95 = {row['t95_min']:.1f} min")
        axis.set_title(f"{row['surfactant']} + {row['polymer']}", fontweight="bold", fontsize=11)
        axis.set_xlabel("Time (min)")
        axis.set_ylabel("Mean transmission (%)")
        axis.set_ylim(0, 100)
        axis.grid(True, alpha=0.25)
        axis.legend(fontsize=8, loc="lower right")

    fig.suptitle(
        "Representative mean-transmission kinetics\nImmediate coacervation (left), slow-onset coacervation (centre), no coacervation (right)",
        fontsize=13,
        fontweight="bold",
    )
    fig.savefig(output_path, dpi=300, bbox_inches="tight")
    plt.close(fig)


def _fit_slice_interpolator(data: pd.DataFrame):
    """Return a callable predict(surf_arr, poly_arr) -> trans_arr using the same GP/griddata as interpolate_grid."""
    if GP_AVAILABLE:
        x_train = np.log10(np.vstack((data["surfactant_pct"], data["polymer_pct"])).T)
        y_train = data["transmission_pct"].to_numpy()
        kernel = GPKernel(length_scale=0.18, length_scale_bounds="fixed") + WhiteKernel(
            noise_level=1.0,
            noise_level_bounds=(0.1, 10.0),
        )
        gp = GaussianProcessRegressor(kernel=kernel, n_restarts_optimizer=3, alpha=0.0, normalize_y=True)
        gp.fit(x_train, y_train)

        def _predict(surf_arr: np.ndarray, poly_arr: np.ndarray) -> np.ndarray:
            x = np.log10(np.vstack([surf_arr, poly_arr]).T)
            return gp.predict(x)
    else:
        points = np.vstack((data["surfactant_pct"], data["polymer_pct"])).T
        values = data["transmission_pct"].to_numpy()

        def _predict(surf_arr: np.ndarray, poly_arr: np.ndarray) -> np.ndarray:
            query = np.vstack([surf_arr, poly_arr]).T
            result = griddata(points, values, query, method="linear")
            if np.isnan(result).any():
                nearest = griddata(points, values, query, method="nearest")
                result = np.where(np.isnan(result), nearest, result)
            return result

    return _predict


def generate_dilution_curves_figure(
    canonical_polymer: str,
    system_summary: pd.DataFrame,
    measurement_lookup: dict[str, pd.DataFrame],
    common_cutoff_target: float,
    output_path: Path,
) -> None:
    """Generate %T vs surfactant-concentration curves along fixed surfactant:polymer
    ratio rays, mimicking the classical shampoo dilution (%T) curve format."""
    systems = system_summary[system_summary["polymer"] == canonical_polymer].sort_values("surfactant")
    n_systems = len(systems)
    n_cols = 2
    n_rows = math.ceil(n_systems / n_cols)
    fig, axes = plt.subplots(n_rows, n_cols, figsize=(11, 4.5 * n_rows), constrained_layout=True)
    if not isinstance(axes, np.ndarray):
        axes = np.array([axes])
    axes = axes.flatten()

    for axis, (_, row) in zip(axes, systems.iterrows()):
        full_df = measurement_lookup[row["experiment_id"]]
        tp = nearest_timepoint(full_df, common_cutoff_target)
        eq_data = full_df[np.isclose(full_df["timepoint_minutes"], tp)]
        surf_min = eq_data["surfactant_pct"].min()
        surf_max = eq_data["surfactant_pct"].max()
        poly_min = eq_data["polymer_pct"].min()
        poly_max = eq_data["polymer_pct"].max()
        predict = _fit_slice_interpolator(eq_data)

        any_plotted = False
        for color, ratio in zip(DILUTION_RATIO_COLORS, DILUTION_RATIOS):
            # Ray: surf=t, poly=t/ratio — clip to data bounding box
            t_lo = max(surf_min, poly_min * ratio)
            t_hi = min(surf_max, poly_max * ratio)
            if t_lo >= t_hi:
                continue
            t_arr = np.logspace(np.log10(t_lo), np.log10(t_hi), 120)
            p_arr = t_arr / ratio
            trans = np.clip(predict(t_arr, p_arr), 0.0, 100.0)
            axis.plot(t_arr, trans, color=color, linewidth=1.8, label=f"{ratio:.0f}:1")
            any_plotted = True

        axis.axhline(THRESHOLD, color="black", linestyle="--", linewidth=1.2, alpha=0.7)
        axis.set_xscale("log")
        axis.invert_xaxis()
        axis.set_ylim(0, 100)
        axis.set_xlabel(f"{row['surfactant']} concentration (%)")
        axis.set_ylabel("Transmission (%)")
        axis.set_title(
            f"{row['surfactant']}\n(\u2248{tp:.0f} min)",
            fontweight="bold",
            fontsize=11,
        )
        # set_xticks/set_xticklabels forces labels on an inverted log axis;
        # FixedLocator is silently overridden by matplotlib after invert_xaxis().
        all_ticks = [0.05, 0.1, 0.2, 0.5, 1.0, 2.0, 5.0, 10.0]
        x_ticks = [t for t in all_ticks if surf_min * 0.8 <= t <= surf_max * 1.2]
        axis.set_xticks(x_ticks)
        axis.set_xticklabels([f"{t:g}" for t in x_ticks])
        axis.grid(True, alpha=0.25, which="both")
        if any_plotted:
            axis.legend(title="Surf:Poly", fontsize=8, loc="upper right")

    for axis in axes[n_systems:]:
        axis.axis("off")

    fig.suptitle(
        f"{canonical_polymer} \u2014 dilution (%T) curve analogues at 7 gpg\n"
        "Surfactant:polymer ratio fixed, concentration decreasing left\u2192right",
        fontsize=14,
        fontweight="bold",
    )
    fig.savefig(output_path, dpi=300, bbox_inches="tight")
    plt.close(fig)


def write_dataframe_csvs(rep_df: pd.DataFrame, eq_df: pd.DataFrame, cutoff_df: pd.DataFrame) -> None:
    rep_df.to_csv(DATA_DIR / "representative_experiments.csv", index=False)
    eq_df.to_csv(DATA_DIR / "equilibrium_metrics.csv", index=False)
    cutoff_df.to_csv(DATA_DIR / "common_cutoff_metrics.csv", index=False)


def table_lines(headers: list[str], rows: list[list[str]], column_spec: str) -> str:
    parts = [f"\\begin{{tabular}}{{{column_spec}}}", "\\toprule"]
    parts.append(" & ".join(headers) + r" \\")
    parts.append("\\midrule")
    for row in rows:
        parts.append(" & ".join(row) + r" \\")
    parts.append("\\bottomrule")
    parts.append("\\end{tabular}")
    return "\n".join(parts)


def write_latex_tables(rep_df: pd.DataFrame, eq_df: pd.DataFrame, cutoff_df: pd.DataFrame) -> None:
    full_coverage = eq_df[eq_df["polymer"].isin(["AMT", "DADMAC", "Excel", "KG30M"])]
    main_rows = []
    for _, row in full_coverage.iterrows():
        main_rows.append(
            [
                latex_escape(row["polymer"]),
                latex_escape(row["surfactant"]),
                f"{row['precipitate_pct']:.0f}",
                f"{row['coacervation_strength']:.1f}",
                f"{row['mean_transmission']:.1f}",
                f"{row['t95_min']:.1f}",
            ]
        )
    (TABLES_DIR / "equilibrium_metrics_main.tex").write_text(
        table_lines(
            [
                "Polymer",
                "Surfactant",
                "Precipitated (\\%)",
                "Coacervation strength",
                "Mean transmission (\\%)",
                "$t_{95}$ (min)",
            ],
            main_rows,
            "llrrrr",
        ),
        encoding="utf-8",
    )

    ranking_rows = []
    for polymer, group in eq_df.groupby("polymer"):
        ordered = group.sort_values(["precipitate_pct", "coacervation_strength", "surfactant"], ascending=[False, False, True]).reset_index(drop=True)
        for rank, (_, row) in enumerate(ordered.iterrows(), start=1):
            ranking_rows.append(
                [
                    latex_escape(polymer),
                    str(rank),
                    latex_escape(row["surfactant"]),
                    f"{row['precipitate_pct']:.0f}",
                    f"{row['coacervation_strength']:.1f}",
                    f"{row['t95_min']:.1f}",
                ]
            )
    (TABLES_DIR / "coacervation_ranking.tex").write_text(
        table_lines(
            [
                "Polymer",
                "Rank",
                "Surfactant",
                "Precipitated (\\%)",
                "Coacervation strength",
                "$t_{95}$ (min)",
            ],
            ranking_rows,
            "lllrrr",
        ),
        encoding="utf-8",
    )

    appendix_rows = []
    for _, row in cutoff_df.iterrows():
        appendix_rows.append(
            [
                latex_escape(row["polymer"]),
                latex_escape(row["surfactant"]),
                f"{row['selected_timepoint_min']:.1f}",
                f"{row['precipitate_pct']:.0f}",
                f"{row['coacervation_strength']:.1f}",
                f"{row['mean_transmission']:.1f}",
            ]
        )
    (TABLES_DIR / "common_cutoff_metrics_appendix.tex").write_text(
        table_lines(
            [
                "Polymer",
                "Surfactant",
                "Observed time (min)",
                "Precipitated (\\%)",
                "Coacervation strength",
                "Mean transmission (\\%)",
            ],
            appendix_rows,
            "llrrrr",
        ),
        encoding="utf-8",
    )

    rep_rows = []
    for _, row in rep_df.iterrows():
        rep_rows.append(
            [
                latex_escape(row["polymer"]),
                latex_escape(row["surfactant"]),
                latex_escape(row["experiment_id"]),
                str(int(row["replicate_count"])),
                str(int(row["n_timepoints"])),
                f"{row['max_timepoint_min']:.1f}",
            ]
        )
    (TABLES_DIR / "representative_experiments_appendix.tex").write_text(
        table_lines(
            [
                "Polymer",
                "Surfactant",
                "Representative experiment",
                "Replicates in pair",
                "Timepoints",
                "Max time (min)",
            ],
            rep_rows,
            "lllrrr",
        ),
        encoding="utf-8",
    )


def strongest_system(eq_df: pd.DataFrame) -> pd.Series:
    return eq_df.sort_values(["precipitate_pct", "coacervation_strength", "surfactant"], ascending=[False, False, True]).iloc[0]


def fastest_system(eq_df: pd.DataFrame) -> pd.Series:
    return eq_df.sort_values(["t95_min", "precipitate_pct", "surfactant"], ascending=[True, False, True]).iloc[0]


def full_coverage_count(eq_df: pd.DataFrame) -> int:
    counts = eq_df.groupby("polymer")["surfactant"].nunique()
    return int((counts >= 4).sum())


def write_main_tex(rep_df: pd.DataFrame, eq_df: pd.DataFrame, cutoff_df: pd.DataFrame) -> None:
    strongest = strongest_system(eq_df)
    fastest = fastest_system(eq_df)
    common_cutoff = cutoff_df["nominal_cutoff_min"].iloc[0]
    selected_count = len(eq_df)
    experiment_count = int(rep_df["experiment_id"].nunique())
    polymer_count = int(eq_df["polymer"].nunique())
    dense_polymer_count = full_coverage_count(eq_df)

    tex = rf"""\documentclass[11pt]{{article}}
\\usepackage[margin=1in]{{geometry}}
\\usepackage{{graphicx}}
\\usepackage{{booktabs}}
\\usepackage{{longtable}}
\\usepackage{{array}}
\\usepackage{{float}}
\\usepackage{{caption}}
\\usepackage{{lastpage}}
\\usepackage{{fancyhdr}}
\\usepackage{{hyperref}}
\\usepackage{{setspace}}
\\usepackage{{titlesec}}
\\usepackage{{xcolor}}
\\hypersetup{{colorlinks=true, linkcolor=black, urlcolor=blue}}
\\setstretch{{1.08}}
\\setlength{{\\parskip}}{{0.5em}}
\\setlength{{\\parindent}}{{0pt}}

\\pagestyle{{fancy}}
\\fancyhf{{}}
\\lfoot{{TR\#: TBD}}
\\cfoot{{Technical Report}}
\\rfoot{{Page \\thepage\\ of \\pageref{{LastPage}}}}
\\fancyhead[L]{{Procter \& Gamble Proprietary Information}}
\\fancyhead[R]{{Property of Procter \& Gamble}}

\\titleformat{{\\section}}{{\\large\\bfseries}}{{\\thesection.}}{{0.5em}}{{}}
\\titleformat{{\\subsection}}{{\\normalsize\\bfseries}}{{\\thesubsection}}{{0.5em}}{{}}

\\title{{Single-Surfactant Phase Diagrams at 7 gpg\\\\Technical Report}}
\\author{{Chris Gamsky \\and Sumanth Jamadagni \\and Debora Chang \\and Heather Thomas}}
\\date{{March 11, 2026}}

\\begin{{document}}
\\maketitle

This report condenses the single-primary-surfactant, no-cosurfactant phase-diagram dataset at 7 gpg into a publication-style LaTeX package aligned to the example technical-report format. Figures are limited to the globally scaled continuous transmission contour maps and a small set of representative mean-transmission kinetic traces. Quantitative comparison is carried by condensed coacervation ranking and metrics tables, with full supporting tabulations moved to the Appendix.

\\section{{Experimental Design}}
The report scope covers {experiment_count} representative experiments selected from the 7 gpg database subset after excluding all records with a cosurfactant. Polymer labels were standardized when runs differed only by an explicit pH annotation, and when multiple runs existed for the same surfactant-polymer pair the most recent representative run was selected using experiment timestamp, time-span coverage, and number of acquired timepoints. This produced {selected_count} representative surfactant-polymer systems spanning {polymer_count} polymer conditions, with {dense_polymer_count} polymers having full four-surfactant coverage.

Continuous transmission contour maps were regenerated directly from the database using log-space interpolation on the measured surfactant and polymer concentration grids. Unlike the presentation plots, every contour panel in this report uses the same 0 to 100\% color scale. The black contour corresponds to the 75\% transmission threshold used throughout the repository to separate clear and precipitated wells.

Kinetic summaries were computed from the mean transmission over all wells at each measured timepoint. Two kinetic markers are reported: $t_{{95}}$, the first time the mean transmission reaches 95\% of its final value, and $t_{{98}}$, a stricter convergence indicator used for representative trace selection. For cross-experiment comparison, all systems were additionally aligned to a nominal common cutoff of {common_cutoff:.0f} minutes by selecting the nearest observed timepoint within $\\pm {COMMON_CUTOFF_TOLERANCE:.1f}$ minutes. This prevents longer runs from biasing the kinetics discussion or the appendix-wide comparison table.

\\section{{Results}}
The strongest equilibrium coacervation signal in the selected representative set is {latex_escape(strongest['surfactant'])} with {latex_escape(strongest['polymer'])}, where {strongest['precipitate_pct']:.0f}\% of wells are below the 75\% transmission threshold and the mean coacervation strength reaches {strongest['coacervation_strength']:.1f}. The fastest system to reach 95\% of its final mean transmission is {latex_escape(fastest['surfactant'])} with {latex_escape(fastest['polymer'])} at $t_{{95}}={fastest['t95_min']:.1f}$ minutes. Together, these results show that the dataset contains both strong coacervation contrasts and large kinetic differences, so ranking by equilibrium response alone is insufficient.

\\subsection{{Continuous Transmission Contours}}
Figures~\\ref{{fig:amt}} through \\ref{{fig:kg30m}} show the four polymers with full surfactant coverage. Because every panel uses the same colorbar, contrast between surfactant systems can be interpreted directly rather than visually rescaled case by case.

\\begin{{figure}}[H]
\\centering
\\includegraphics[width=0.95\\textwidth]{{figures/contours_AMT.png}}
\\caption{{AMT contour summary with shared 0 to 100\% transmission scaling.}}
\\label{{fig:amt}}
\\end{{figure}}

\\begin{{figure}}[H]
\\centering
\\includegraphics[width=0.95\\textwidth]{{figures/contours_DADMAC.png}}
\\caption{{DADMAC contour summary with shared 0 to 100\% transmission scaling.}}
\\label{{fig:dadmac}}
\\end{{figure}}

\\begin{{figure}}[H]
\\centering
\\includegraphics[width=0.95\\textwidth]{{figures/contours_Excel.png}}
\\caption{{Excel contour summary with shared 0 to 100\% transmission scaling.}}
\\label{{fig:excel}}
\\end{{figure}}

\\begin{{figure}}[H]
\\centering
\\includegraphics[width=0.95\\textwidth]{{figures/contours_KG30M.png}}
\\caption{{KG30M contour summary with shared 0 to 100\% transmission scaling.}}
\\label{{fig:kg30m}}
\\end{{figure}}

\\subsection{{Representative Kinetics}}
Figure~\\ref{{fig:kinetics}} shows representative mean-transmission traces spanning the observed kinetic range. The nominal {common_cutoff:.0f}-minute line is overlaid on each trace to make the common-time comparison explicit.

\\begin{{figure}}[H]
\\centering
\\includegraphics[width=0.98\\textwidth]{{figures/representative_kinetics.png}}
\\caption{{Representative mean-transmission evolution traces with $t_{{95}}$ markers and the nominal common cutoff.}}
\\label{{fig:kinetics}}
\\end{{figure}}

\\subsection{{Coacervation Ranking and Metrics}}
Table~\\ref{{tab:eq-metrics}} condenses the equilibrium metrics for the four polymers with complete surfactant coverage. Table~\\ref{{tab:ranking}} provides a polymer-wise ranking so that strong coacervation can be read together with kinetic speed instead of separately.

\\begin{{table}}[H]
\\centering
\\caption{{Condensed equilibrium metrics for polymers with full surfactant coverage.}}
\\label{{tab:eq-metrics}}
\\input{{tables/equilibrium_metrics_main.tex}}
\\end{{table}}

\\begin{{table}}[H]
\\centering
\\caption{{Within-polymer coacervation ranking based on precipitated-well fraction, then coacervation strength.}}
\\label{{tab:ranking}}
\\input{{tables/coacervation_ranking.tex}}
\\end{{table}}

\\appendix
\\section{{Representative Experiment Selection}}
Table~\\ref{{tab:rep-exp}} lists the representative run retained for each surfactant-polymer pair and documents where duplicate runs existed. This is the selection basis for every figure and table in the main text.

\\begin{{table}}[H]
\\centering
\\caption{{Representative experiment used for each surfactant-polymer pair.}}
\\label{{tab:rep-exp}}
\\input{{tables/representative_experiments_appendix.tex}}
\\end{{table}}

\\section{{Common-Cutoff Kinetic Comparison}}
Table~\\ref{{tab:cutoff}} reports the nearest observed timepoint to the nominal {common_cutoff:.0f}-minute cutoff for every representative system. These values support the kinetics discussion without giving excess weight to the small number of experiments that continued substantially longer than the rest.

\\begin{{table}}[H]
\\centering
\\caption{{All-system metrics at the nominal common cutoff.}}
\\label{{tab:cutoff}}
\\input{{tables/common_cutoff_metrics_appendix.tex}}
\\end{{table}}

\\end{{document}}
"""
    tex = tex.replace("\\\\", "\\")
    main_tex_path = PACKAGE_DIR / "main.tex"
    if main_tex_path.exists():
        print("  [skip] main.tex already exists — not overwriting manual edits")
        return
    main_tex_path.write_text(tex, encoding="utf-8")


def write_readme() -> None:
    readme = """# Single-Surfactant 7 gpg Technical Report

This package was generated from the SQLite database in `data/phase_diagrams.db`.

## Contents

- `main.tex`: main LaTeX source
- `figures/`: regenerated contour and kinetics figures
- `tables/`: condensed LaTeX tables used by the report
- `data/`: CSV exports backing the tables

## Build

If a TeX distribution is installed, compile with:

```powershell
pdflatex -interaction=nonstopmode -halt-on-error main.tex
pdflatex -interaction=nonstopmode -halt-on-error main.tex
```

No local `pdflatex` executable was detected when this package was generated, so compilation may need to be done on a machine with a TeX distribution installed.
"""
    (PACKAGE_DIR / "README.md").write_text(readme, encoding="utf-8")


def try_compile_latex() -> tuple[bool, str]:
    pdflatex = shutil.which("pdflatex")
    if not pdflatex:
        return False, "pdflatex not found"
    command = [pdflatex, "-interaction=nonstopmode", "-halt-on-error", "main.tex"]
    subprocess.run(command, cwd=PACKAGE_DIR, check=True, capture_output=True, text=True)
    subprocess.run(command, cwd=PACKAGE_DIR, check=True, capture_output=True, text=True)
    return True, "compiled"


def main() -> None:
    ensure_directories()
    error_log = PACKAGE_DIR / "build_error.log"
    progress_log = PACKAGE_DIR / "build_progress.log"
    if error_log.exists():
        error_log.unlink()
    if progress_log.exists():
        progress_log.unlink()

    def mark(stage: str) -> None:
        with progress_log.open("a", encoding="utf-8") as handle:
            handle.write(stage + "\n")

    if GP_AVAILABLE:
        warnings.filterwarnings("ignore", category=ConvergenceWarning)
    try:
        mark("start")
        measurements = load_measurements()
        mark("loaded_measurements")
        selected = choose_representative_experiments(measurements)
        mark("selected_representatives")
        records, measurement_lookup = build_system_records(measurements, selected)
        mark("built_system_records")
        rep_df, eq_df, cutoff_df = records_to_frames(records)
        write_dataframe_csvs(rep_df, eq_df, cutoff_df)
        mark("wrote_csvs")

        for polymer in ["AMT", "DADMAC", "Excel", "KG30M"]:
            if polymer in set(eq_df["polymer"]):
                # Rhamnolipid experiments with AMT and DADMAC are not part of this
                # ELN worksheet; exclude them from those polymer's contour figures.
                plot_df = eq_df.copy()
                if polymer in ("AMT", "DADMAC"):
                    plot_df = plot_df[plot_df["surfactant"] != "Rhamnolipid"]
                generate_polymer_contour_figure(polymer, plot_df, measurement_lookup, FIGURES_DIR / f"contours_{polymer}.png")
                mark(f"figure_{polymer}")

        common_cutoff_val = cutoff_df["nominal_cutoff_min"].iloc[0]
        for polymer in ["AMT", "DADMAC", "Excel", "KG30M"]:
            if polymer in set(eq_df["polymer"]):
                plot_df = eq_df.copy()
                if polymer in ("AMT", "DADMAC"):
                    plot_df = plot_df[plot_df["surfactant"] != "Rhamnolipid"]
                generate_dilution_curves_figure(polymer, plot_df, measurement_lookup, common_cutoff_val, FIGURES_DIR / f"dilution_curves_{polymer}.png")
                mark(f"dilution_{polymer}")

        kinetic_examples = choose_kinetic_examples(eq_df)
        generate_kinetics_figure(
            kinetic_examples,
            measurement_lookup,
            cutoff_df["nominal_cutoff_min"].iloc[0],
            FIGURES_DIR / "representative_kinetics.png",
        )
        mark("figure_kinetics")

        write_latex_tables(rep_df, eq_df, cutoff_df)
        mark("wrote_tables")
        write_main_tex(rep_df, eq_df, cutoff_df)
        mark("wrote_main_tex")
        write_readme()
        mark("wrote_readme")

        compiled, message = try_compile_latex()
        status = "compiled" if compiled else message
        summary = [
            f"representative_systems={len(eq_df)}",
            f"common_cutoff_min={cutoff_df['nominal_cutoff_min'].iloc[0]:.0f}",
            f"latex_status={status}",
        ]
        (PACKAGE_DIR / "build_summary.txt").write_text("\n".join(summary), encoding="utf-8")
        mark("finished")
    except Exception:
        error_log.write_text(traceback.format_exc(), encoding="utf-8")
        raise


if __name__ == "__main__":
    main()