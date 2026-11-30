import json
import math
import unittest
from pathlib import Path

import duckdb
import numpy as np
from sklearn.ensemble import HistGradientBoostingRegressor

from src.models.model_utils import (
    FORBIDDEN_PREDICTOR_COLS,
    _to_float64_nan,
    build_feature_matrix,
    compute_regression_metrics,
    encode_stations,
    fit_station_mapping,
    load_declared_feature_cols,
    sha256_file,
)
from src.models.split_datasets import SPLITS_OUTPUT_DIR
from src.models.train_models import EXPERIMENT_DIR, HGBR_HYPERPARAMS


class TestModelUtilsAndLeakage(unittest.TestCase):
    def test_declared_features_and_leakage_guard(self) -> None:
        cols = load_declared_feature_cols()
        self.assertEqual(len(cols), 39)
        self.assertEqual(len(FORBIDDEN_PREDICTOR_COLS.intersection(cols)), 0)

        dummy_dict = {c: np.array([1.0, 2.0]) for c in cols}
        dummy_dict["station_id"] = np.array(["site_5102", "site_5106"])
        dummy_dict["aq_value"] = np.array([10.0, 20.0])

        with self.assertRaises(ValueError):
            build_feature_matrix(dummy_dict, cols + ["aq_value"], {"site_5102": 0, "site_5106": 1})
        with self.assertRaises(ValueError):
            build_feature_matrix(
                dummy_dict, cols + ["is_primary_training_eligible"], {"site_5102": 0, "site_5106": 1}
            )

    def test_station_encoding_and_unknown_station_error(self) -> None:
        mapping = fit_station_mapping(["site_5399", "site_5102", "site_5106", "site_5102"])
        self.assertEqual(mapping, {"site_5102": 0, "site_5106": 1, "site_5399": 2})

        encoded = encode_stations(["site_5399", "site_5102"], mapping)
        np.testing.assert_array_equal(encoded, np.array([2.0, 0.0]))

        with self.assertRaises(ValueError):
            encode_stations(["site_5102", "site_9999"], mapping)

    def test_native_nan_preservation_and_training_only_fit(self) -> None:
        masked = np.ma.masked_array([1.0, 99.0, 3.0], mask=[False, True, False])
        converted = _to_float64_nan(masked)
        self.assertTrue(np.isnan(converted[1]))
        self.assertEqual(converted[0], 1.0)

        rng = np.random.default_rng(42)
        X_train = rng.normal(size=(120, 4))
        X_train[::5, 0] = np.nan  # Native NaNs in training features
        X_train[:, 3] = rng.integers(0, 3, size=120).astype(float)
        y_train = 10.0 + 2.0 * np.nan_to_num(X_train[:, 0], nan=0.0) + X_train[:, 3]

        X_val = rng.normal(size=(20, 4))
        X_val[0, 0] = np.nan
        X_val[:, 3] = rng.integers(0, 3, size=20).astype(float)

        m1 = HistGradientBoostingRegressor(**HGBR_HYPERPARAMS, categorical_features=[3])
        m1.fit(X_train, y_train)
        pred1 = m1.predict(X_val)

        m2 = HistGradientBoostingRegressor(**HGBR_HYPERPARAMS, categorical_features=[3])
        m2.fit(X_train, y_train)
        pred2 = m2.predict(X_val)

        np.testing.assert_array_equal(pred1, pred2)
        self.assertFalse(np.any(np.isnan(pred1)))

    def test_synthetic_metrics(self) -> None:
        y_true = np.array([10.0, 20.0, 30.0])
        y_pred = np.array([12.0, 18.0, 30.0])
        m = compute_regression_metrics(y_true, y_pred)
        self.assertEqual(m["total_eligible_targets"], 3)
        self.assertEqual(m["non_null_predictions"], 3)
        self.assertEqual(m["coverage_pct"], 100.0)
        self.assertAlmostEqual(m["mae"], 4.0 / 3.0, places=6)
        self.assertAlmostEqual(m["rmse"], math.sqrt(8.0 / 3.0), places=6)
        # ss_res = 8, ss_tot = 200 -> R2 = 1 - 8/200 = 0.96
        self.assertAlmostEqual(m["r2"], 0.96, places=6)

        # Constant target -> R2 must be None
        m_const = compute_regression_metrics(np.array([5.0, 5.0]), np.array([4.0, 6.0]))
        self.assertIsNone(m_const["r2"])


class TestHGBRExperimentOutputs(unittest.TestCase):
    def test_12_models_val_only_and_row_accounting(self) -> None:
        manifest_path = EXPERIMENT_DIR / "experiment_manifest.json"
        self.assertTrue(manifest_path.exists(), f"Missing {manifest_path}")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

        self.assertEqual(manifest["evaluation_split"], "val_only")
        self.assertFalse(manifest["test_split_accessed"])
        self.assertEqual(manifest["hyperparams"], HGBR_HYPERPARAMS)
        self.assertEqual(len(manifest["models"]), 12)
        self.assertEqual(len(manifest["validation_prediction_files"]), 6)

        # Verify train_models.py does not touch test.parquet
        train_src = Path("src/models/train_models.py").read_text(encoding="utf-8")
        self.assertNotIn("test.parquet", train_src)

        for mod in manifest["models"]:
            mp = Path(mod["model_path"])
            self.assertTrue(mp.exists(), f"Missing {mp}")
            self.assertEqual(sha256_file(mp), mod["model_sha256"])

        con = duckdb.connect()
        try:
            for pf in manifest["validation_prediction_files"]:
                vpq = Path(pf["output_path"])
                self.assertTrue(vpq.exists(), f"Missing {vpq}")
                self.assertEqual(sha256_file(vpq), pf["sha256"])

                src_val = SPLITS_OUTPUT_DIR / pf["protocol"] / f"lead_{pf['lead_hours_nominal']}h" / "val.parquet"
                src_count = con.execute(f"SELECT COUNT(*) FROM read_parquet('{src_val.as_posix()}')").fetchone()[0]
                out_count = con.execute(f"SELECT COUNT(*) FROM read_parquet('{vpq.as_posix()}')").fetchone()[0]
                self.assertEqual(out_count, src_count)

                dups = con.execute(
                    f"""
                    SELECT COUNT(*) - COUNT(DISTINCT (station_id, parameter_name, valid_timestamp_ist))
                    FROM read_parquet('{vpq.as_posix()}')
                    """
                ).fetchone()[0]
                self.assertEqual(dups, 0)
        finally:
            con.close()
