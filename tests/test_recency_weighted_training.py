import csv
import json
import unittest
from pathlib import Path

import duckdb
import numpy as np

from src.models.model_utils import sha256_file
from src.models.split_datasets import SPLITS_OUTPUT_DIR
from src.models.train_models import HGBR_HYPERPARAMS
from src.models.train_recency_residual_models import (
    PROTOCOL,
    RECENCY_EXPERIMENT_DIR,
    VARIANTS,
    compute_recency_weights,
    fetch_windowed_train_columns,
)
from src.models.train_residual_models import REFERENCE_COL, load_residual_predictor_cols


class TestRecencyWeightingUnit(unittest.TestCase):
    def test_weight_formula_half_life_normalization_and_neff(self) -> None:
        ts = np.array(
            [
                "2023-01-01T00:00:00",
                "2023-07-02T00:00:00",  # 182 days later
                "2023-12-31T00:00:00",  # 364 days after first
            ],
            dtype="datetime64[s]",
        )
        w, stats = compute_recency_weights(ts, half_life_days=182.0)

        self.assertAlmostEqual(float(np.mean(w)), 1.0, places=6)
        self.assertAlmostEqual(stats["weight_mean"], 1.0, places=6)
        # Half-life ratio: row at age=182d has half the weight of row at age=0d
        self.assertAlmostEqual(w[1] / w[2], 0.5, places=6)
        self.assertAlmostEqual(w[0] / w[2], 0.25, places=6)

        expected_neff = (np.sum(w) ** 2) / np.sum(w ** 2)
        self.assertAlmostEqual(stats["effective_sample_size"], expected_neff, places=2)
        self.assertLess(stats["effective_sample_size"], 3.0)

    def test_rolling_window_coverage_guard_raises_on_insufficient_data(self) -> None:
        con = duckdb.connect()
        try:
            train_pq = SPLITS_OUTPUT_DIR / PROTOCOL / "lead_24h" / "train.parquet"
            cols = load_residual_predictor_cols()
            # Future cutoff inside train leaves < MIN_SEASON_ROWS -> must raise, never substitute
            with self.assertRaises(ValueError):
                fetch_windowed_train_columns(
                    con, train_pq, "PM2.5", cols, window_start="2023-12-25 00:00:00"
                )
        finally:
            con.close()


class TestRecencyExperimentOutputs(unittest.TestCase):
    def test_30_era5_models_checksums_and_matched_subset(self) -> None:
        manifest_path = RECENCY_EXPERIMENT_DIR / "experiment_manifest.json"
        self.assertTrue(manifest_path.exists(), f"Missing {manifest_path}")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

        self.assertEqual(manifest["protocol"], PROTOCOL)
        self.assertEqual(manifest["evaluation_split"], "val_only")
        self.assertFalse(manifest["test_split_accessed"])
        self.assertEqual(manifest["excluded_reference_col"], REFERENCE_COL)
        self.assertEqual(manifest["categorical_feature_indices"], [38])
        self.assertEqual(manifest["hyperparams"], HGBR_HYPERPARAMS)
        self.assertEqual(len(manifest["models"]), 30)
        self.assertEqual(len(manifest["validation_prediction_files"]), 15)

        src = Path("src/models/train_recency_residual_models.py").read_text(encoding="utf-8")
        self.assertNotIn("test.parquet", src)

        for mod in manifest["models"]:
            self.assertEqual(mod["protocol"], PROTOCOL)
            mp = Path(mod["model_path"])
            self.assertTrue(mp.exists(), f"Missing {mp}")
            self.assertEqual(sha256_file(mp), mod["model_sha256"])

        con = duckdb.connect()
        try:
            src_val = SPLITS_OUTPUT_DIR / PROTOCOL / "lead_24h" / "val.parquet"
            expected_val_rows = con.execute(
                f"SELECT COUNT(*) FROM read_parquet('{src_val.as_posix()}')"
            ).fetchone()[0]

            for pf in manifest["validation_prediction_files"]:
                self.assertEqual(pf["protocol"], PROTOCOL)
                vpq = Path(pf["output_path"])
                self.assertTrue(vpq.exists(), f"Missing {vpq}")
                self.assertEqual(sha256_file(vpq), pf["sha256"])
                self.assertEqual(pf["total_rows"], expected_val_rows)

                bad_nulls = con.execute(
                    f"""
                    SELECT COUNT(*) FROM read_parquet('{vpq.as_posix()}')
                    WHERE aq_roll_mean_168h IS NULL AND prediction IS NOT NULL
                    """
                ).fetchone()[0]
                self.assertEqual(bad_nulls, 0)
        finally:
            con.close()

        csv_path = Path(manifest["val_metrics_csv"])
        self.assertTrue(csv_path.exists())
        self.assertEqual(sha256_file(csv_path), manifest["val_metrics_csv_sha256"])

        with open(csv_path, "r", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(len(rows), len(VARIANTS) * 3 * 2 * 4 * 2)
        matched = [r for r in rows if r["eval_scope"] == "matched_subset"]
        for r in matched:
            self.assertEqual(r["total_eligible_targets"], r["non_null_predictions"])
            self.assertEqual(float(r["coverage_pct"]), 100.0)
