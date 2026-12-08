import csv
import json
import unittest
from pathlib import Path

import duckdb
import numpy as np

from src.models.model_utils import build_feature_matrix, fit_station_mapping, sha256_file
from src.models.split_datasets import SPLITS_OUTPUT_DIR
from src.models.train_feature_ablation import (
    ABLATION_ARMS,
    ABLATION_EXPERIMENT_DIR,
    AQ_PREDICTOR_COLS,
    TEMPORAL_PREDICTOR_COLS,
    WEATHER_PREDICTOR_COLS,
    validate_ablation_feature_groups,
)
from src.models.train_models import HGBR_HYPERPARAMS
from src.models.train_residual_models import REFERENCE_COL


class TestFeatureAblationUnit(unittest.TestCase):
    def test_disjoint_groups_and_dynamic_cat_indices(self) -> None:
        validate_ablation_feature_groups()
        self.assertEqual(len(AQ_PREDICTOR_COLS), 13)
        self.assertEqual(len(WEATHER_PREDICTOR_COLS), 14)
        self.assertEqual(len(TEMPORAL_PREDICTOR_COLS), 11)
        self.assertNotIn(REFERENCE_COL, AQ_PREDICTOR_COLS)

        mapping = fit_station_mapping(["site_5102", "site_5106"])
        for arm_name, cols in ABLATION_ARMS.items():
            self.assertNotIn(REFERENCE_COL, cols)
            dummy = {c: np.array([1.0, 2.0]) for c in cols}
            dummy["station_id"] = np.array(["site_5102", "site_5106"])
            X, cat_idx = build_feature_matrix(dummy, cols, mapping)
            self.assertEqual(X.shape, (2, len(cols) + 1))
            self.assertEqual(cat_idx, len(cols), f"Bad cat_idx for {arm_name}")


class TestFeatureAblationOutputs(unittest.TestCase):
    def test_72_models_checksums_and_matched_subset(self) -> None:
        manifest_path = ABLATION_EXPERIMENT_DIR / "experiment_manifest.json"
        self.assertTrue(manifest_path.exists(), f"Missing {manifest_path}")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

        self.assertEqual(manifest["evaluation_split"], "val_only")
        self.assertFalse(manifest["test_split_accessed"])
        self.assertEqual(manifest["excluded_reference_col"], REFERENCE_COL)
        self.assertEqual(manifest["hyperparams"], HGBR_HYPERPARAMS)
        self.assertEqual(len(manifest["models"]), 72)
        self.assertEqual(len(manifest["validation_prediction_files"]), 36)

        src = Path("src/models/train_feature_ablation.py").read_text(encoding="utf-8")
        self.assertNotIn("test.parquet", src)

        for mod in manifest["models"]:
            arm = mod["variant"]
            self.assertEqual(mod["num_numeric_predictors"], len(ABLATION_ARMS[arm]))
            self.assertEqual(mod["categorical_feature_indices"], [len(ABLATION_ARMS[arm])])
            mp = Path(mod["model_path"])
            self.assertTrue(mp.exists(), f"Missing {mp}")
            self.assertEqual(sha256_file(mp), mod["model_sha256"])

        con = duckdb.connect()
        try:
            for pf in manifest["validation_prediction_files"]:
                vpq = Path(pf["output_path"])
                self.assertTrue(vpq.exists(), f"Missing {vpq}")
                self.assertEqual(sha256_file(vpq), pf["sha256"])

                src_val = (
                    SPLITS_OUTPUT_DIR / pf["protocol"] / f"lead_{pf['lead_hours_nominal']}h" / "val.parquet"
                )
                src_count = con.execute(
                    f"SELECT COUNT(*) FROM read_parquet('{src_val.as_posix()}')"
                ).fetchone()[0]
                self.assertEqual(pf["total_rows"], src_count)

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
        self.assertEqual(len(rows), len(ABLATION_ARMS) * 2 * 3 * 2 * 4 * 2)
        matched = [r for r in rows if r["eval_scope"] == "matched_subset"]
        for r in matched:
            self.assertEqual(r["total_eligible_targets"], r["non_null_predictions"])
            self.assertEqual(float(r["coverage_pct"]), 100.0)
