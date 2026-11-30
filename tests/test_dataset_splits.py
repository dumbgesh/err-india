import json
import sys
import unittest
from pathlib import Path

import duckdb

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "features"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "models"))
import build_aligned_dataset as bad  # noqa: E402
import split_datasets as sd  # noqa: E402


class TestDatasetSplits(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.con = duckdb.connect()
        cls.manifest_path = sd.SPLITS_OUTPUT_DIR / "split_manifest.json"
        if not cls.manifest_path.exists():
            sd.run_splitting()
        cls.manifest = json.loads(cls.manifest_path.read_text(encoding="utf-8"))

    @classmethod
    def tearDownClass(cls) -> None:
        cls.con.close()

    def test_row_accounting_and_checksums(self) -> None:
        for proto_name, pdata in self.manifest["protocols"].items():
            for h_key, hdata in pdata["horizons"].items():
                src_rows = self.con.execute(
                    f"SELECT COUNT(*) FROM read_parquet('{hdata['source_path']}')"
                ).fetchone()[0]
                split_sum = 0
                for sname, sinfo in hdata["splits"].items():
                    p = Path(sinfo["output_path"])
                    self.assertTrue(p.exists())
                    self.assertEqual(bad.compute_sha256(p), sinfo["sha256"])
                    cnt, uniq = self.con.execute(
                        f"SELECT COUNT(*), COUNT(DISTINCT (station_id, parameter_name, valid_timestamp_ist)) FROM read_parquet('{p.as_posix()}')"
                    ).fetchone()
                    self.assertEqual(cnt, sinfo["total_rows"])
                    self.assertEqual(uniq, cnt)
                    split_sum += cnt
                self.assertEqual(split_sum, src_rows, f"{proto_name} {h_key} row mismatch")

    def test_strict_chronological_non_overlap(self) -> None:
        for proto_name, pdata in self.manifest["protocols"].items():
            for h_key, hdata in pdata["horizons"].items():
                tr_max = self.con.execute(
                    f"SELECT MAX(valid_timestamp_ist) FROM read_parquet('{hdata['splits']['train']['output_path']}')"
                ).fetchone()[0]
                va_min, va_max = self.con.execute(
                    f"SELECT MIN(valid_timestamp_ist), MAX(valid_timestamp_ist) FROM read_parquet('{hdata['splits']['val']['output_path']}')"
                ).fetchone()
                te_min = self.con.execute(
                    f"SELECT MIN(valid_timestamp_ist) FROM read_parquet('{hdata['splits']['test']['output_path']}')"
                ).fetchone()[0]
                self.assertLess(tr_max, va_min, f"{proto_name} {h_key} train/val overlap")
                self.assertLess(va_max, te_min, f"{proto_name} {h_key} val/test overlap")

    def test_expected_eligible_counts_and_model_isolation(self) -> None:
        era5_24 = self.manifest["protocols"]["era5_historical"]["horizons"]["24h"]["splits"]
        self.assertEqual(era5_24["train"]["eligible_rows"], 149929)
        self.assertEqual(era5_24["val"]["eligible_rows"], 37511)
        self.assertEqual(era5_24["test"]["eligible_rows"], 36333)

        icon_24 = self.manifest["protocols"]["icon_global_backtest"]["horizons"]["24h"]["splits"]
        self.assertEqual(icon_24["train"]["eligible_rows"], 37511)
        self.assertEqual(icon_24["val"]["eligible_rows"], 22513)
        self.assertEqual(icon_24["test"]["eligible_rows"], 13820)
        self.assertEqual(icon_24["test"]["stations"], ["site_5399"])

        # Verify model isolation
        era5_models = self.con.execute(
            f"SELECT LIST(DISTINCT weather_model) FILTER (WHERE weather_model IS NOT NULL) FROM read_parquet('{era5_24['train']['output_path']}')"
        ).fetchone()[0]
        self.assertEqual(era5_models, ["era5"])
        icon_models = self.con.execute(
            f"SELECT LIST(DISTINCT weather_model) FILTER (WHERE weather_model IS NOT NULL) FROM read_parquet('{icon_24['train']['output_path']}')"
        ).fetchone()[0]
        self.assertEqual(icon_models, ["icon_global"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
