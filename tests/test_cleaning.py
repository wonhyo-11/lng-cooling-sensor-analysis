"""Unit tests for the LNG cooling sensor cleaning and analysis pipeline."""

import unittest
from pathlib import Path

import pandas as pd

from scripts.analyze_cooling import (
    RUN_SPECS,
    clean_sensor_window,
    load_hwinfo_csv,
    parse_hwinfo_time_to_seconds,
    slice_load_window,
    unwrap_monotonic_seconds,
)

ROOT = Path(__file__).resolve().parent.parent
RAW_DIR = ROOT / "data" / "raw"


class CoolingCleaningTests(unittest.TestCase):
    def test_parse_hwinfo_time_formats(self) -> None:
        self.assertAlmostEqual(parse_hwinfo_time_to_seconds("36:43.0"), 2203.0)
        self.assertAlmostEqual(parse_hwinfo_time_to_seconds("22:26:46.334"), 80806.334)
        self.assertIsNone(parse_hwinfo_time_to_seconds(""))

    def test_unwrap_monotonic_seconds_handles_hour_rollover(self) -> None:
        s = pd.Series([3590.0, 3598.0, 2.0, 10.0])
        unwrapped = unwrap_monotonic_seconds(s)
        self.assertEqual(list(unwrapped), [3590.0, 3598.0, 3602.0, 3610.0])

    def test_clean_sensor_window_flags_clock_drop_and_temp_spike(self) -> None:
        df = pd.DataFrame(
            {
                "cpu_usage_pct": [100.0] * 7,
                "core_clock_mhz": [3590.0, 3590.0, 2400.0, 3590.0, 3590.0, 3590.0, 3590.0],
                "temp_avg_c": [60.0, 60.0, 52.0, 60.0, 68.0, 60.0, 60.0],
            }
        )
        cleaned, counts = clean_sensor_window(df, rolling_window=5)
        self.assertEqual(counts["core_clock_lt_3000MHz"], 1)
        self.assertEqual(counts["temp_sudden_drop"], 1)
        self.assertEqual(counts["temp_sudden_jump"], 1)
        self.assertEqual(int(cleaned["keep"].sum()), 5)

    def test_all_nine_raw_csvs_load_and_slice_cleanly(self) -> None:
        for spec in RUN_SPECS:
            raw_path = RAW_DIR / spec.filename
            self.assertTrue(raw_path.exists(), f"Missing raw file: {spec.filename}")
            df = load_hwinfo_csv(raw_path)
            windowed = slice_load_window(df, target_duration_min=spec.target_duration_min)
            cleaned, _ = clean_sensor_window(windowed)
            self.assertGreater(len(windowed), 200)
            self.assertGreater(int(cleaned["keep"].sum()), 150)
            # Cleaned full-load clock must stay above 3000 MHz
            self.assertGreaterEqual(cleaned.loc[cleaned["keep"], "core_clock_mhz"].min(), 3000.0)


if __name__ == "__main__":
    unittest.main()
