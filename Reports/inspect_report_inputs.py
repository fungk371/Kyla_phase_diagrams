from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import fitz
import pandas as pd


ROOT = Path(__file__).resolve().parents[1]
REPORTS_DIR = ROOT / "Reports"
PDF_PATH = REPORTS_DIR / "tech report example.pdf"
DB_PATH = ROOT / "data" / "phase_diagrams.db"


def extract_pdf_excerpt() -> None:
    doc = fitz.open(PDF_PATH)
    output_lines: list[str] = [f"pages: {doc.page_count}", ""]

    for page_index in range(min(6, doc.page_count)):
        page = doc.load_page(page_index)
        text = page.get_text("text").replace("\x00", " ").strip()
        output_lines.append(f"--- PAGE {page_index + 1} ---")
        output_lines.append(text[:5000])
        output_lines.append("")

    (REPORTS_DIR / "example_report_excerpt.txt").write_text(
        "\n".join(output_lines),
        encoding="utf-8",
    )


def analyze_single_surfactant_subset() -> None:
    conn = sqlite3.connect(DB_PATH)

    measurements = pd.read_sql_query(
        """
        SELECT experiment_id,
               experiment_name,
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
        WHERE ABS(COALESCE(water_hardness_gpg, 7.0) - 7.0) < 1e-6
          AND (cosurfactant_name IS NULL
               OR TRIM(cosurfactant_name) = ''
               OR LOWER(TRIM(cosurfactant_name)) IN ('none', 'nan'))
        ORDER BY surfactant_name, polymer_name, experiment_id, timepoint_minutes, well
        """,
        conn,
    )

    conn.close()

    experiment_summary = (
        measurements[["experiment_id", "experiment_name", "surfactant_name", "polymer_name"]]
        .drop_duplicates()
        .sort_values(["surfactant_name", "polymer_name", "experiment_id"])
        .reset_index(drop=True)
    )

    timepoints_by_experiment = {
        experiment_id: sorted(group["timepoint_minutes"].unique().tolist())
        for experiment_id, group in measurements.groupby("experiment_id")
    }

    common_timepoints = sorted(
        set.intersection(
            *[
                set(group["timepoint_minutes"].unique().tolist())
                for _, group in measurements.groupby("experiment_id")
            ]
        )
    ) if not measurements.empty else []

    report_text: list[str] = []
    report_text.append(f"measurements: {len(measurements)}")
    report_text.append(f"experiments: {experiment_summary['experiment_id'].nunique()}")
    report_text.append("")
    report_text.append("EXPERIMENTS")
    report_text.append(experiment_summary.to_string(index=False))
    report_text.append("")
    report_text.append(f"COMMON_TIMEPOINTS: {common_timepoints}")
    report_text.append("")
    report_text.append("TIMEPOINTS_BY_EXPERIMENT")
    for experiment_id, timepoints in timepoints_by_experiment.items():
        report_text.append(f"{experiment_id}: {timepoints}")

    (REPORTS_DIR / "single_surfactant_subset_summary.txt").write_text(
        "\n".join(report_text),
        encoding="utf-8",
    )

    experiment_summary.to_csv(REPORTS_DIR / "single_surfactant_experiments.csv", index=False)
    with (REPORTS_DIR / "single_surfactant_timepoints.json").open("w", encoding="utf-8") as handle:
        json.dump(
            {
                "common_timepoints": common_timepoints,
                "timepoints_by_experiment": timepoints_by_experiment,
            },
            handle,
            indent=2,
        )


def main() -> None:
    extract_pdf_excerpt()
    analyze_single_surfactant_subset()


if __name__ == "__main__":
    main()