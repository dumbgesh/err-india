import csv
import json
import unittest
from pathlib import Path

import duckdb
import numpy as np

from src.models.model_utils import (
    FORBIDDEN_PREDICTOR_COLS,
    build_feature_matrix,
    encode_stations,
    fit_station_mapping,
    sha256_file,
)
from src.models.split_datasets import SPLITS_OUTPUT_DIR
from src.models.train_models import HGBR_HYPERPARAMS
from src.models.train_residual_models import (
    REFERENCE_COL,
    RESIDUAL_EXPERIMENT_DIR,
    _extended_metrics,
    load_residual_predictor_cols,
    reconstruct_predictions,
)


class TestResidualModelUnit(unittest.TestCase):
    def test_reference_exclusion_and_leakage_guard(self) -> None:
        cols = load_residual_predictor_cols()
        self.assertEqual(len(cols), 38)
        self.assertNotIn(REFERENCE_COL, cols)
        self.assertEqual(len(FORBIDDEN_PREDICTOR_COLS.intersection(cols)), 0)

        dummy = {c: np.array([1.0, 2.0]) for c in cols}
        dummy["station_id"] = np.array(["site_5102", "site_5106"])
        dummy["aq_value"] = np.array([10.0, 20.0])
        dummy["residual_target"] = np.array([1.0, 2.0])

        mapping = fit_station_mapping(["site_5106", "site_5102"])
        self.assertEqual(mapping, {"site_5102": 0, "site_5106": 1})
        X, cat_idx = build_feature_matrix(dummy, cols, mapping)
        self.assertEqual(X.shape, (2, 39))
        self.assertEqual(cat_idx, 38)

        with self.assertRaises(ValueError):
            build_feature_matrix(dummy, cols + ["aq_value"], mapping)
        with self.assertRaises(ValueError):
            encode_stations(["site_5102", "site_unknown"], mapping)

    def test_residual_reconstruction_null_and_negative_handling(self) -> None:
        pred_res = np.array([5.0, -15.0, 3.0], dtype=np.float64)
        roll_168 = np.array([20.0, 10.0, np.nan], dtype=np.float64)
        recon = reconstruct_predictions(pred_res, roll_168)

        self.assertAlmostEqual(recon[0], 25.0)
        # Negative reconstructed prediction (-5.0) must NOT be clipped to 0
        self.assertAlmostEqual(recon[1], -5.0)
        # Missing reference must remain NaN
        self.assertTrue(np.isnan(recon[2]))

        y_true = np.array([24.0, 2.0, 15.0], dtype=np.float64)
        m = _extended_metrics(y_true, recon)
        self.assertEqual(m["total_eligible_targets"], 3)
        self.assertEqual(m["non_null_predictions"], 2)
        self.assertEqual(m["negative_prediction_count"], 1)
        self.assertAlmostEqual(m["coverage_pct"], 66.6667, places=4)


class TestResidualExperimentOutputs(unittest.TestCase):
    def test_manifest_models_checksums_and_matched_subset(self) -> None:
        manifest_path = RESIDUAL_EXPERIMENT_DIR / "experiment_manifest.json"
        self.assertTrue(manifest_path.exists(), f"Missing {manifest_path}")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

        self.assertEqual(manifest["evaluation_split"], "val_only")
        self.assertFalse(manifest["test_split_accessed"])
        self.assertEqual(manifest["excluded_reference_col"], REFERENCE_COL)
        self.assertEqual(manifest["categorical_feature_indices"], [38])
        self.assertEqual(manifest["hyperparams"], HGBR_HYPERPARAMS)
        self.assertEqual(len(manifest["models"]), 12)
        self.assertEqual(len(manifest["validation_prediction_files"]), 6)

        src = Path("src/models/train_residual_models.py").read_text(encoding="utf-8")
        self.assertNotIn("test.parquet", src)

        for mod in manifest["models"]:
            mp = Path(mod["model_path"])
            self.assertTrue(mp.exists(), f"Missing {mp}")
            self.assertEqual(sha256_file(mp), mod["model_sha256"])
            self.assertEqual(
                mod["train_eligible_total_rows"],
                mod["train_used_rows"] + mod["train_excluded_null_ref_rows"],
            )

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
                out_count = con.execute(
                    f"SELECT COUNT(*) FROM read_parquet('{vpq.as_posix()}')"
                ).fetchone()[0]
                self.assertEqual(out_count, src_count)

                # Missing aq_roll_mean_168h must leave prediction NULL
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
        matched = [r for r in rows if r["eval_scope"] == "matched_subset"]
        self.assertEqual(len(matched), 48)
        for r in matched:
            self.assertEqual(r["total_eligible_targets"], r["non_null_predictions"])
            self.assertEqual(float(r["coverage_pct"]), 100.0)
