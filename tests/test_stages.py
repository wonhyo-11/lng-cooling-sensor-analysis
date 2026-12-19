import unittest
from pathlib import Path
from scripts.analyze_cooling import (
    RUN_SPECS, load_hwinfo_csv, slice_load_window, clean_sensor_window,
    filter_stages, summarize_run,
)


class FilterAudit(unittest.TestCase):
    def test_sequential_counts_and_means(self):
        raw = Path(__file__).resolve().parents[1] / "data" / "raw"
        for spec in RUN_SPECS:
            frame = slice_load_window(load_hwinfo_csv(raw / spec.filename), spec.target_duration_min)
            clean, reasons = clean_sensor_window(frame)
            rows = filter_stages(clean)
            summary = summarize_run(spec, clean, reasons)
            self.assertEqual(sum(r["newly_excluded"] for r in rows), summary["removed_rows"])
            self.assertEqual(rows[-1]["avg_temp_c"], summary["clean_avg_temp_c"])
            if spec.filename == "closed_no_ice3.CSV":
                self.assertEqual([r["retained"] for r in rows], [899, 899, 543, 478])
                self.assertEqual([r["avg_temp_c"] for r in rows], [69.74, 69.74, 75.53, 74.56])
            if spec.filename == "closed_no_ice.CSV":
                self.assertIsNone(summary["clean_avg_power_w"])
                self.assertEqual(summary["thermal_flag_readable"], 0)
                self.assertIsNone(summary["thermal_flag_yes"])
            if spec.experiment == "exp3_30min":
                self.assertEqual(summary["thermal_flag_readable"], summary["window_rows"])
                self.assertEqual(summary["thermal_flag_yes"], 0)
