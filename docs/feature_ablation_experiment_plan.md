# Feature Ablation Experiment Plan — Residual-Target HGBR (Phase 09)

Read-only experimental design to quantify the individual and combined contributions of **AQ-history**, **weather**, and **temporal** feature groups to **Residual-Target `HistGradientBoostingRegressor`** forecasting. **No code was modified, no models were trained, and no test splits were accessed.**

---

## 1. Objective & Feature Group Membership

Starting from the `39` declared features in `data/processed/model_features/feature_manifest.json` and excluding the residual reconstruction reference `aq_roll_mean_168h`, the remaining `38` numeric predictors partition cleanly into three disjoint groups (plus train-fitted `station_id` as a categorical predictor in every arm):

1. **AQ-History Group (`13` numeric features — `AQ_FEATURE_COLS` excluding `aq_roll_mean_168h`):**
   - Lags (`5`): `aq_origin_lag_0h`, `aq_origin_lag_1h`, `aq_origin_lag_24h`, `aq_origin_lag_48h`, `aq_origin_lag_168h`
   - Rolling stats (`7`): `aq_roll_mean_24h`, `aq_roll_std_24h`, `aq_roll_count_24h`, `aq_roll_mean_72h`, `aq_roll_std_72h`, `aq_roll_count_72h`, `aq_roll_count_168h`
   - Difference (`1`): `aq_origin_diff_24h`
2. **Weather Group (`14` numeric features — `WEATHER_FEATURE_COLS`):**
   - Raw (`7`): `temperature_2m`, `relative_humidity_2m`, `wind_speed_10m`, `wind_direction_10m`, `precipitation`, `surface_pressure`, `cloud_cover`
   - Derived (`7`): `wind_u`, `wind_v`, `dew_point_approx_c`, `vpd_hpa`, `pressure_tendency_3h`, `temp_change_3h`, `precip_roll_sum_6h`
3. **Temporal Group (`11` numeric features — `TEMPORAL_FEATURE_COLS`):**
   - Calendar (`5`): `hour_ist`, `day_of_week`, `is_weekend`, `month`, `season_code`
   - Cyclical (`6`): `hour_sin`, `hour_cos`, `dow_sin`, `dow_cos`, `month_sin`, `month_cos`

---

## 2. Experimental Combinations & Expected Model Count

Each combination is trained across **2 protocols** (`era5_historical`, `icon_global_backtest`) × **3 horizons** (`24h`, `48h`, `72h`) × **2 pollutants** (`PM2.5`, `PM10`) = **`12` models per combination**:

| Variant | Feature Groups | Numeric Predictors | Total Predictors (+`station_id`) | `categorical_features` Index | New Models |
| --- | --- | --- | --- | --- | --- |
| `aq_only` | AQ-history | `13` | `14` | `[13]` | `12` |
| `weather_only` | Weather | `14` | `15` | `[14]` | `12` |
| `temporal_only` | Temporal | `11` | `12` | `[11]` | `12` |
| `aq_weather` | AQ-history + Weather | `27` | `28` | `[27]` | `12` |
| `aq_temporal` | AQ-history + Temporal | `24` | `25` | `[24]` | `12` |
| `weather_temporal` | Weather + Temporal | `25` | `26` | `[25]` | `12` |
| `all_features` (Control) | All three groups | `38` | `39` | `[38]` | `0` (reuse `hist_gradient_boosting_residual`) |

- **Total new models to train:** **`72`** (`6` new ablation arms × `12`), compared directly against the **`12`** existing `all_features` residual control models (`84` total evaluated configurations).

---

## 3. Data Requirements & Missingness

- **Splits:** Existing chronological `train.parquet` and `val.parquet` under `data/processed/model_splits/` (`test.parquet` untouched).
- **Training eligibility:** `is_training_target_valid = TRUE AND is_primary_training_eligible = TRUE AND aq_value IS NOT NULL AND aq_roll_mean_168h IS NOT NULL`.
- **Native missingness:** Preserve `NaN` values in all AQ and ICON weather predictors (no imputers/scalers). Note that `weather_only` / `temporal_only` still require non-null `aq_roll_mean_168h` for `residual_target` and reconstruction, so their validation coverage (`99.86%`–`100.0%` ERA5, `96.75%`–`98.84%` ICON) matches `all_features` identically.

---

## 4. Leakage & Experimental Controls

- **Target & Reconstruction:** `residual_target = aq_value - aq_roll_mean_168h`; `prediction = predicted_residual + aq_roll_mean_168h` (unclipped, `NULL` preserved when `aq_roll_mean_168h` is `NULL`).
- **Predictor Guard:** Assert `aq_roll_mean_168h` and all `FORBIDDEN_PREDICTOR_COLS` (`aq_value`, `residual_target`, QA flags, timestamps, identifiers) are absent from every ablation subset.
- **Station Encoding:** Fit `station_mapping` strictly on `train` rows and raise `ValueError` on unknown stations.
- **Model Config:** Fixed `HistGradientBoostingRegressor` (`max_iter=300`, `learning_rate=0.05`, `max_leaf_nodes=31`, `min_samples_leaf=50`, `l2_regularization=1.0`, `early_stopping=False`, `random_state=42`, `categorical_features=[len(numeric_cols)]`). No hyperparameter tuning.

---

## 5. Evaluation Methodology & Output Structure

- **Matched Validation Comparison:** Evaluate on `val.parquet` only (`test_split_accessed = False`). For every `(protocol, horizon, station_id, parameter_name)`, evaluate all `7` arms, `hist_gradient_boosting` (absolute), and the best baseline on the **exact same `matched_subset`** rows, plus `full_eligible` and `ALL` aggregates.
- **Metrics:** `RMSE`, `MAE`, `R²`, `mean_bias`, `coverage_pct`, `negative_prediction_count`, plus `rmse_diff_vs_all_features` and `rmse_imp_pct_vs_all_features` (measuring marginal value of adding/removing each group).
- **Isolated Output Directory:** `data/processed/ml_experiments/hist_gradient_boosting_residual_ablation/`
  - `models/{variant}/{protocol}/lead_{24,48,72}h/{pm25,pm10}_hgbr.joblib` (`72` artifacts)
  - `predictions/{variant}/{protocol}/lead_{24,48,72}h/val_predictions.parquet` (`36` Parquets)
  - `val_metrics.csv` and `experiment_manifest.json` (feature lists, `cat_idx`, row counts, SHA-256 checksums).

---

## 6. Required Tests (`tests/test_feature_ablation.py`)

1. Disjointness & completeness of `AQ`, `WEATHER`, and `TEMPORAL` groups (`13 + 14 + 11 == 38`, `aq_roll_mean_168h` absent).
2. `categorical_features` index equals `len(numeric_cols)` for each of the `6` ablation subsets.
3. Forbidden/leakage column guard and train-only `station_mapping` verification.
4. Output manifest (`72` models, `36` prediction Parquets, `test_split_accessed == False`, SHA-256 checksums).
5. Matched-subset row consistency (`coverage_pct == 100.0`, identical row counts across all `7` arms).
