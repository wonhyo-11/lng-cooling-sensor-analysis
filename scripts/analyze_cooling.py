"""Reproducible HWiNFO sensor data cleaning and cooling-efficiency analysis.

Processes real thermal stress-test CSV logs recorded across three experimental
rounds (Exp 1: 10-15 min, Exp 2: 20 min, Exp 3: 30 min) under three enclosure
cooling conditions for the 2026 LNG Hybrid Data Center Cooling project:
  - Open / No Ice
  - Closed / No Ice
  - Closed / With Ice (cold-source cooling simulation)

Handles real-world HWiNFO CSV quirks:
  - Mixed UTF-8 / CP949 byte sequences from Korean Windows Excel/HWiNFO exports
  - Mixed timestamp formats (`MM:SS.s` vs `HH:MM:SS.fff`) with midnight/hour wrap
  - Duplicate column names (`CPU 전체 [°C]`)
  - Automated steady-load window detection & multi-rule anomaly filtering
"""

from __future__ import annotations

import argparse
import csv
import io
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd


@dataclass(frozen=True)
class RunSpec:
    experiment: str
    condition_id: str
    condition_label: str
    filename: str
    target_duration_min: float


RUN_SPECS: Tuple[RunSpec, ...] = (
    RunSpec("exp1", "open_no_ice", "Open / No Ice", "opened_no_ice.CSV", 10.0),
    RunSpec("exp1", "closed_no_ice", "Closed / No Ice", "closed_no_ice.CSV", 15.0),
    RunSpec("exp1", "closed_with_ice", "Closed / With Ice", "closed_with_ice.CSV", 15.0),
    RunSpec("exp2_20min", "open_no_ice", "Open / No Ice", "opened_no_ice2.CSV", 20.0),
    RunSpec("exp2_20min", "closed_no_ice", "Closed / No Ice", "closed_no_ice2.CSV", 20.0),
    RunSpec("exp2_20min", "closed_with_ice", "Closed / With Ice", "closed_with_ice2.CSV", 20.0),
    RunSpec("exp3_30min", "open_no_ice", "Open / No Ice", "opened_no_ice3.CSV", 30.0),
    RunSpec("exp3_30min", "closed_no_ice", "Closed / No Ice", "closed_no_ice3.CSV", 30.0),
    RunSpec("exp3_30min", "closed_with_ice", "Closed / With Ice", "closed_with_ice3.CSV", 30.0),
)

CONDITION_COLORS = {
    "Open / No Ice": "#2563EB",
    "Closed / No Ice": "#DC2626",
    "Closed / With Ice": "#059669",
}


def parse_hwinfo_time_to_seconds(value: str) -> Optional[float]:
    """Parse HWiNFO `Time` strings (`MM:SS.s` or `HH:MM:SS.fff`) into seconds."""
    text = str(value).strip()
    if not text:
        return None
    parts = text.split(":")
    try:
        if len(parts) == 2:
            minutes, seconds = float(parts[0]), float(parts[1])
            return minutes * 60.0 + seconds
        if len(parts) == 3:
            hours, minutes, seconds = float(parts[0]), float(parts[1]), float(parts[2])
            return hours * 3600.0 + minutes * 60.0 + seconds
    except ValueError:
        return None
    return None


def unwrap_monotonic_seconds(raw_seconds: pd.Series) -> pd.Series:
    """Unwrap wrap-arounds (e.g. 59:59 -> 00:01 or 23:59:59 -> 00:00:01)."""
    values = raw_seconds.to_numpy(dtype=float)
    unwrapped = np.copy(values)
    offset = 0.0
    prev = np.nan
    for idx, val in enumerate(values):
        if np.isnan(val):
            unwrapped[idx] = np.nan
            continue
        if not np.isnan(prev) and val + offset < prev - 60.0:
            # Handle 1-hour wrap for MM:SS.s exports or 24-hour wrap for HH:MM:SS
            step = 3600.0 if (prev - (val + offset)) < 3700.0 else 86400.0
            offset += step
        unwrapped[idx] = val + offset
        prev = unwrapped[idx]
    return pd.Series(unwrapped, index=raw_seconds.index, dtype=float)


def _find_first_col(header: List[str], patterns: Tuple[str, ...]) -> int:
    for pattern in patterns:
        for idx, col in enumerate(header):
            if pattern in col:
                return idx
    raise KeyError(f"Could not find any column matching {patterns}")


def load_hwinfo_csv(path: Path) -> pd.DataFrame:
    """Resiliently load an HWiNFO CSV containing mixed UTF-8/CP949 bytes."""
    # Decode categorical cells separately. Broken exports can merge adjacent
    # flags into one value even when the total column count still matches.
    raw_text = path.read_bytes().decode("utf-8-sig", errors="surrogateescape")
    reader = csv.reader(io.StringIO(raw_text))
    rows = list(reader)
    if len(rows) < 2:
        raise ValueError(f"CSV has insufficient rows: {path}")

    header = rows[0]
    col_date = _find_first_col(header, ("Date",))
    col_time = _find_first_col(header, ("Time",))
    col_clock = _find_first_col(header, ("코어 클럭 (avg)", "Core Clocks (avg)"))
    col_eff_clock = _find_first_col(header, ("코어 유효 클럭 (avg)", "Core Effective Clocks (avg)"))
    col_usage = _find_first_col(header, ("총 CPU 사용량", "Total CPU Usage", "코어 사용량 (avg)"))
    col_temp_avg = _find_first_col(header, ("코어 온도 (avg)", "Core Temperatures (avg)"))
    col_temp_pkg = _find_first_col(header, ("CPU 전체", "CPU Package"))
    col_power = _find_first_col(header, ("CPU 패키지 전력 소비", "CPU Package Power"))

    col_thermal = next((i for i, col in enumerate(header)
                        if "코어 열 조절 (avg)" in col or "Core Thermal Throttling (avg)" in col), None)
    records = []
    for orig_row_no, row in enumerate(rows[1:], start=2):
        if len(row) <= max(col_date, col_time, col_clock, col_eff_clock, col_usage, col_temp_avg, col_temp_pkg, col_power):
            continue
        date_val = row[col_date].strip()
        time_val = row[col_time].strip()
        # Skip repeated header rows that HWiNFO sometimes appends at the footer
        if date_val == "Date" or time_val == "Time":
            continue
        flag = None
        if col_thermal is not None and col_thermal < len(row):
            raw = row[col_thermal].strip().encode("utf-8", errors="surrogateescape")
            for codec in ("utf-8", "cp949"):
                try:
                    label = raw.decode(codec).lower()
                except UnicodeDecodeError:
                    continue
                flag = {"아니요": 0, "예": 1, "no": 0, "yes": 1}.get(label)
                if flag is not None:
                    break
        power_ok = col_thermal is None or col_power < col_thermal or flag is not None
        records.append(
            {
                "row_in_original": orig_row_no,
                "date": date_val,
                "time_str": time_val,
                "time_sec_raw": parse_hwinfo_time_to_seconds(time_val),
                "cpu_usage_pct": pd.to_numeric(row[col_usage], errors="coerce"),
                "core_clock_mhz": pd.to_numeric(row[col_clock], errors="coerce"),
                "eff_clock_mhz": pd.to_numeric(row[col_eff_clock], errors="coerce"),
                "temp_avg_c": pd.to_numeric(row[col_temp_avg], errors="coerce"),
                "temp_pkg_c": pd.to_numeric(row[col_temp_pkg], errors="coerce"),
                "thermal_flag": flag,
                "pkg_power_w": pd.to_numeric(row[col_power], errors="coerce") if power_ok else np.nan,
            }
        )

    df = pd.DataFrame(records)
    df["time_sec_unwrapped"] = unwrap_monotonic_seconds(df["time_sec_raw"])
    return df


def slice_load_window(
    df: pd.DataFrame,
    target_duration_min: float,
    usage_threshold: float = 95.0,
) -> pd.DataFrame:
    """Detect steady full-load start and slice up to `target_duration_min`."""
    high_load = df["cpu_usage_pct"] >= usage_threshold
    # Require 3 consecutive samples >= threshold to avoid single pre-load spikes
    sustained = high_load & high_load.shift(-1, fill_value=False) & high_load.shift(-2, fill_value=False)
    start_candidates = df.index[sustained]
    if len(start_candidates) == 0:
        raise ValueError("No sustained full-load window detected in dataset")

    start_idx = int(start_candidates[0])
    sliced = df.loc[start_idx:].copy().reset_index(drop=True)
    t0 = sliced["time_sec_unwrapped"].iloc[0]
    sliced["elapsed_s"] = sliced["time_sec_unwrapped"] - t0
    sliced["elapsed_min"] = sliced["elapsed_s"] / 60.0

    # Keep rows within target_duration_min (inclusive with small 2s sampling margin)
    windowed = sliced[sliced["elapsed_min"] <= target_duration_min + (2.0 / 60.0)].copy()
    # Trim trailing cooldown rows after stress test stops
    last_high = windowed.index[windowed["cpu_usage_pct"] >= usage_threshold]
    if len(last_high) > 0:
        windowed = windowed.loc[: int(last_high[-1])].copy()
    return windowed.reset_index(drop=True)


def clean_sensor_window(
    windowed: pd.DataFrame,
    *,
    min_cpu_usage_pct: float = 95.0,
    min_core_clock_mhz: float = 3000.0,
    rolling_window: int = 11,
    temp_drop_threshold_c: float = 3.0,
    temp_jump_threshold_c: float = 3.0,
) -> Tuple[pd.DataFrame, Dict[str, int]]:
    """Flag rows outside the chosen comparison conditions.

    Rules match the original engineering contest cleaning criteria:
      1. Missing sensor value (`temp_avg_c`, `cpu_usage_pct`, or `core_clock_mhz` is NaN)
      2. `cpu_usage_pct < 95%` (load dropout)
      3. `core_clock_mhz < 3000 MHz` (frequency dip)
      4. Sudden temperature drop vs centered rolling median (`temp_avg_c < med - 3.0°C`)
      5. Sudden temperature jump vs centered rolling median (`temp_avg_c > med + 3.0°C`)
    """
    df = windowed.copy()
    rolling_med = df["temp_avg_c"].rolling(window=rolling_window, center=True, min_periods=3).median()
    df["temp_rolling_med_c"] = rolling_med
    df["temp_residual_c"] = df["temp_avg_c"] - rolling_med

    flag_missing = df[["temp_avg_c", "cpu_usage_pct", "core_clock_mhz"]].isna().any(axis=1)
    flag_low_usage = df["cpu_usage_pct"] < min_cpu_usage_pct
    flag_low_clock = df["core_clock_mhz"] < min_core_clock_mhz
    flag_temp_drop = df["temp_residual_c"] < -temp_drop_threshold_c
    flag_temp_jump = df["temp_residual_c"] > temp_jump_threshold_c

    reasons: List[str] = []
    for m, u, c, d, j in zip(flag_missing, flag_low_usage, flag_low_clock, flag_temp_drop, flag_temp_jump):
        tags = []
        if m:
            tags.append("missing_sensor_value")
        if u:
            tags.append("cpu_usage_lt_95")
        if c:
            tags.append("core_clock_lt_3000MHz")
        if d:
            tags.append("temp_sudden_drop")
        if j:
            tags.append("temp_sudden_jump")
        reasons.append(";".join(tags))

    df["remove_reason"] = reasons
    df["keep"] = df["remove_reason"] == ""

    reason_counts = {
        "missing_sensor_value": int(flag_missing.sum()),
        "cpu_usage_lt_95": int(flag_low_usage.sum()),
        "core_clock_lt_3000MHz": int(flag_low_clock.sum()),
        "temp_sudden_drop": int(flag_temp_drop.sum()),
        "temp_sudden_jump": int(flag_temp_jump.sum()),
    }
    return df, reason_counts


def summarize_run(spec: RunSpec, cleaned_df: pd.DataFrame, reason_counts: Dict[str, int]) -> Dict[str, object]:
    """Compute raw vs cleaned summary metrics for a single experimental run."""
    valid = cleaned_df[cleaned_df["keep"]]
    total_rows = len(cleaned_df)
    valid_rows = len(valid)
    removed_rows = total_rows - valid_rows
    removal_rate = (removed_rows / total_rows * 100.0) if total_rows else 0.0

    power = valid["pkg_power_w"].dropna()
    return {
        "experiment": spec.experiment,
        "condition": spec.condition_label,
        "file": spec.filename,
        "target_duration_min": spec.target_duration_min,
        "actual_duration_min": round(float(cleaned_df["elapsed_min"].max()), 2),
        "window_rows": total_rows,
        "thermal_flag_readable": int(cleaned_df["thermal_flag"].notna().sum()),
        "thermal_flag_yes": (int(cleaned_df["thermal_flag"].sum())
                             if cleaned_df["thermal_flag"].notna().any() else None),
        "valid_rows": valid_rows,
        "removed_rows": removed_rows,
        "removal_rate_pct": round(removal_rate, 1),
        "raw_avg_temp_c": round(float(cleaned_df["temp_avg_c"].mean()), 2),
        "clean_avg_temp_c": round(float(valid["temp_avg_c"].mean()), 2),
        "clean_std_temp_c": round(float(valid["temp_avg_c"].std()), 2),
        "clean_min_temp_c": round(float(valid["temp_avg_c"].min()), 1),
        "clean_max_temp_c": round(float(valid["temp_avg_c"].max()), 1),
        "clean_avg_clock_mhz": round(float(valid["core_clock_mhz"].mean()), 1),
        "clean_avg_eff_clock_mhz": round(float(valid["eff_clock_mhz"].mean()), 1),
        "clean_avg_power_w": round(float(power.mean()), 2) if power.gt(0).any() else None,
        **reason_counts,
    }


def plot_summary_bars(summary_df: pd.DataFrame, out_path: Path) -> None:
    """Plot cleaned average CPU temperature and anomaly removal rate by experiment."""
    experiments = ["exp1", "exp2_20min", "exp3_30min"]
    exp_labels = ["Exp 1\n(10–15 min)", "Exp 2\n(20 min)", "Exp 3\n(30 min)"]
    conditions = ["Open / No Ice", "Closed / No Ice", "Closed / With Ice"]

    fig, axes = plt.subplots(1, 2, figsize=(12.5, 4.8), dpi=150)
    x = np.arange(len(experiments))
    width = 0.25

    for i, cond in enumerate(conditions):
        sub = summary_df[summary_df["condition"] == cond].set_index("experiment")
        temps = [sub.loc[e, "clean_avg_temp_c"] for e in experiments]
        removals = [sub.loc[e, "removal_rate_pct"] for e in experiments]
        color = CONDITION_COLORS[cond]

        bars1 = axes[0].bar(x + (i - 1) * width, temps, width, label=cond, color=color, alpha=0.9)
        for b, v in zip(bars1, temps):
            axes[0].text(b.get_x() + b.get_width() / 2, v + 0.6, f"{v:.1f}", ha="center", va="bottom", fontsize=8.5)

        bars2 = axes[1].bar(x + (i - 1) * width, removals, width, label=cond, color=color, alpha=0.9)
        for b, v in zip(bars2, removals):
            axes[1].text(b.get_x() + b.get_width() / 2, v + 1.0, f"{v:.1f}%", ha="center", va="bottom", fontsize=8.5)

    axes[0].set_title("Cleaned Mean Core Temperature by Cooling Condition")
    axes[0].set_ylabel("Mean Core Temperature (°C)")
    axes[0].set_xticks(x, exp_labels)
    axes[0].set_ylim(45, 83)
    axes[0].grid(axis="y", linestyle="--", alpha=0.35)
    axes[0].legend(frameon=True, facecolor="white", framealpha=0.92, loc="upper left", ncol=3, fontsize=8.5)

    axes[1].set_title("Fraction excluded by all filters")
    axes[1].set_ylabel("Removed Rows (%)")
    axes[1].set_xticks(x, exp_labels)
    axes[1].set_ylim(0, 62)
    axes[1].grid(axis="y", linestyle="--", alpha=0.35)
    axes[1].legend(frameon=True, facecolor="white", framealpha=0.92, loc="upper left", ncol=3, fontsize=8.5)

    fig.tight_layout()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_path)
    plt.close(fig)


def plot_timeseries_comparison(
    exp_frames: Dict[Tuple[str, str], pd.DataFrame],
    experiment: str,
    title: str,
    out_path: Path,
) -> None:
    """Plot cleaned temperature trajectories across the three cooling conditions."""
    fig, ax = plt.subplots(figsize=(10.5, 4.6), dpi=150)
    for cond in ("Closed / No Ice", "Open / No Ice", "Closed / With Ice"):
        df = exp_frames[(experiment, cond)]
        valid = df[df["keep"]]
        removed = df[~df["keep"]]
        color = CONDITION_COLORS[cond]
        ax.plot(
            valid["elapsed_min"],
            valid["temp_avg_c"],
            color=color,
            linewidth=1.8,
            label=f"{cond} (cleaned mean {valid['temp_avg_c'].mean():.2f}°C)",
        )
        ax.scatter(
            removed["elapsed_min"],
            removed["temp_avg_c"],
            color=color,
            alpha=0.18,
            s=10,
            marker="x",
        )

    ax.set_title(title)
    ax.set_xlabel("Elapsed Full-Load Time (min)")
    ax.set_ylabel("CPU Core Average Temperature (°C)")
    ax.grid(True, linestyle="--", alpha=0.35)
    ax.legend(frameon=False, loc="best")
    fig.tight_layout()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_path)
    plt.close(fig)


def plot_raw_vs_cleaned_diagnostic(df: pd.DataFrame, out_path: Path) -> None:
    """Compare raw and filtered temperatures alongside clock frequency."""
    valid = df[df["keep"]]
    removed = df[~df["keep"]]

    fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(10.5, 6.0), sharex=True, dpi=150)

    ax1.plot(df["elapsed_min"], df["temp_avg_c"], color="#94A3B8", linewidth=1.0, alpha=0.7, label="Raw temperature")
    ax1.plot(valid["elapsed_min"], valid["temp_avg_c"], color="#DC2626", linewidth=1.8, label=f"Cleaned (mean {valid['temp_avg_c'].mean():.2f}°C)")
    ax1.scatter(removed["elapsed_min"], removed["temp_avg_c"], color="#475569", s=14, alpha=0.45, label=f"Excluded samples (n={len(removed)})")
    ax1.set_title("Diagnostic Case: Closed / No Ice (Exp 3, 30 min) — All samples vs filtered subset")
    ax1.set_ylabel("Core Temp (°C)")
    ax1.grid(True, linestyle="--", alpha=0.35)
    ax1.legend(frameon=True, facecolor="white", framealpha=0.92, loc="lower right")

    ax2.plot(df["elapsed_min"], df["core_clock_mhz"], color="#334155", linewidth=1.1, label="Avg Core Clock (MHz)")
    ax2.axhline(3000.0, color="#DC2626", linestyle="--", linewidth=1.2, label="Cleaning threshold (3000 MHz)")
    ax2.set_xlabel("Elapsed Full-Load Time (min)")
    ax2.set_ylabel("Core Clock (MHz)")
    ax2.set_ylim(400, 4150)
    ax2.grid(True, linestyle="--", alpha=0.35)
    ax2.legend(frameon=True, facecolor="white", framealpha=0.95, loc="upper right")

    fig.tight_layout()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_path)
    plt.close(fig)


def filter_stages(frame: pd.DataFrame) -> list[dict]:
    """Use the same flags as clean_sensor_window, without double-counting exclusions."""
    step = frame["remove_reason"].str.split(";")
    stages = []
    kept = pd.Series(True, index=frame.index)
    for label, tags in (
        ("raw", set()),
        ("complete_load", {"missing_sensor_value", "cpu_usage_lt_95"}),
        ("clock", {"core_clock_lt_3000MHz"}),
        ("median", {"temp_sudden_drop", "temp_sudden_jump"}),
    ):
        before = int(kept.sum())
        kept &= ~step.map(lambda values: bool(tags.intersection(values)))
        values = frame.loc[kept, "temp_avg_c"].dropna()
        stages.append(dict(stage=label, retained=int(kept.sum()),
                           newly_excluded=before-int(kept.sum()),
                           avg_temp_c=round(float(values.mean()), 2) if len(values) else None))
    return stages


def run_pipeline(raw_dir: Path, out_dir: Path) -> pd.DataFrame:
    """Execute full cleaning, aggregation, export, and visualization pipeline."""
    stage_rows = []
    summary_rows: List[Dict[str, object]] = []
    exp_frames: Dict[Tuple[str, str], pd.DataFrame] = {}

    for spec in RUN_SPECS:
        df_raw = load_hwinfo_csv(raw_dir / spec.filename)
        windowed = slice_load_window(df_raw, target_duration_min=spec.target_duration_min)
        cleaned, reason_counts = clean_sensor_window(windowed)
        for stage in filter_stages(cleaned):
            stage_rows.append(dict(file=spec.filename, **stage))
        exp_frames[(spec.experiment, spec.condition_label)] = cleaned
        summary_rows.append(summarize_run(spec, cleaned, reason_counts))

    summary_df = pd.DataFrame(summary_rows)
    out_dir.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(stage_rows).to_csv(out_dir / "filter_stages.csv", index=False, lineterminator="\n")
    summary_df.to_csv(out_dir / "summary_metrics.csv", index=False, encoding="utf-8-sig")
    (out_dir / "summary_metrics.json").write_text(
        json.dumps(summary_rows, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    fig_dir = out_dir / "figures"
    plot_summary_bars(summary_df, fig_dir / "cooling_summary_comparison.png")
    plot_timeseries_comparison(
        exp_frames,
        "exp1",
        "Experiment 1 (10–15 min): Cleaned CPU Core Temperature Trajectories",
        fig_dir / "exp1_cleaned_timeseries.png",
    )
    plot_timeseries_comparison(
        exp_frames,
        "exp3_30min",
        "Experiment 3 (30 min): Cleaned CPU Core Temperature Trajectories",
        fig_dir / "exp3_30min_cleaned_timeseries.png",
    )
    plot_raw_vs_cleaned_diagnostic(
        exp_frames[("exp3_30min", "Closed / No Ice")],
        fig_dir / "exp3_closed_no_ice_cleaning_diagnostic.png",
    )
    return summary_df


def main() -> None:
    root = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(description="Analyze LNG cooling sensor CSV logs.")
    parser.add_argument("--raw-dir", type=Path, default=root / "data" / "raw")
    parser.add_argument("--out-dir", type=Path, default=root / "outputs")
    args = parser.parse_args()

    summary_df = run_pipeline(args.raw_dir, args.out_dir)
    print(
        summary_df[
            [
                "experiment",
                "condition",
                "window_rows",
                "valid_rows",
                "removal_rate_pct",
                "raw_avg_temp_c",
                "clean_avg_temp_c",
                "clean_max_temp_c",
                "clean_avg_clock_mhz",
            ]
        ].to_string(index=False)
    )


if __name__ == "__main__":
    main()
