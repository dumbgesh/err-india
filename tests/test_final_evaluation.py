import csv
import json
import unittest
from pathlib import Path

import duckdb

from src.models.evaluate_final_test import FINAL_EVAL_DIR, FROZEN_CANDIDATES
from src.models.model_utils import sha256_file
from src.models.split_datasets import SPLITS_OUTPUT_DIR


class TestFinalEvaluation(unittest.TestCase):
    def test_frozen_candidates_checksums_and_test_outputs(self) -> None:
        manifest_path = FINAL_EVAL_DIR / "final_evaluation_manifest.json"
        self.assertTrue(manifest_path.exists(), f"Missing {manifest_path}")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

        self.assertEqual(manifest["evaluation_split"], "test_locked_final")
        self.assertEqual(set(manifest["frozen_candidates"].keys()), set(FROZEN_CANDIDATES.keys()))
        self.assertEqual(len(manifest["verified_frozen_models"]), 30)
        self.assertEqual(len(manifest["test_prediction_files"]), 18)

        # Verify every frozen model artifact still matches its recorded SHA-256
        for vm in manifest["verified_frozen_models"]:
            mp = Path(vm["model_path"])
            self.assertTrue(mp.exists(), f"Missing {mp}")
            self.assertEqual(sha256_file(mp), vm["verified_model_sha256"])

        con = duckdb.connect()
        try:
            for pf in manifest["test_prediction_files"]:
                tpq = Path(pf["output_path"])
                self.assertTrue(tpq.exists(), f"Missing {tpq}")
                self.assertEqual(sha256_file(tpq), pf["sha256"])

                src_test = (
                    SPLITS_OUTPUT_DIR / pf["protocol"] / f"lead_{pf['lead_hours_nominal']}h" / "test.parquet"
                )
                src_count = con.execute(
                    f"SELECT COUNT(*) FROM read_parquet('{src_test.as_posix()}')"
                ).fetchone()[0]
                if pf["candidate_name"] in ("hl_180d", "aq_only"):
                    expected_rows = con.execute(
                        f"SELECT COUNT(*) FROM read_parquet('{src_test.as_posix()}') WHERE parameter_name = 'PM2.5'"
                    ).fetchone()[0]
                else:
                    expected_rows = src_count
                self.assertEqual(pf["total_rows"], expected_rows)

                dups = con.execute(
                    f"""
                    SELECT COUNT(*) - COUNT(DISTINCT (station_id, parameter_name, valid_timestamp_ist))
                    FROM read_parquet('{tpq.as_posix()}')
                    """
                ).fetchone()[0]
                self.assertEqual(dups, 0)

                if pf["candidate_name"] != "abs_hgbr":
                    bad_nulls = con.execute(
                        f"""
                        SELECT COUNT(*) FROM read_parquet('{tpq.as_posix()}')
                        WHERE aq_roll_mean_168h IS NULL AND prediction IS NOT NULL
                        """
                    ).fetchone()[0]
                    self.assertEqual(bad_nulls, 0)
        finally:
            con.close()

        csv_path = Path(manifest["final_test_metrics_csv"])
        self.assertTrue(csv_path.exists())
        self.assertEqual(sha256_file(csv_path), manifest["final_test_metrics_csv_sha256"])
        with open(csv_path, "r", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(len(rows), manifest["metrics_row_count"])
        matched = [
            r
            for r in rows
            if r["eval_scope"] == "matched_168h"
            and r["candidate_name"] not in ("origin_persistence", "seasonal_diurnal_climatology")
        ]
        for r in matched:
            self.assertEqual(r["total_eligible_targets"], r["non_null_predictions"])
            self.assertEqual(float(r["coverage_pct"]), 100.0)
