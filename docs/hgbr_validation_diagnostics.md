# HGBR Validation Diagnostics (Phase 09)

Read-only diagnostic analysis of the first `HistGradientBoostingRegressor` (HGBR) benchmark (`src/models/train_models.py`) evaluated strictly on chronological validation splits (`era5_historical` 2024; `icon_global_backtest` 2025). **No test splits were accessed or modified.**

---

## 1. Executive Findings

1. **Multi-year concentration decline drives systematic positive bias:** Observed `PM2.5` and `PM10` concentrations fell sharply between training and validation—most severely in ICON (`2024 → 2025`: `site_5106` `PM2.5` mean `26.96 → 12.21` µg/m³, `-54.7%`; `site_5102` `PM2.5` `29.01 → 17.00` µg/m³, `-41.4%`) and substantially in ERA5 (`2019–2023 → 2024`: `site_5106` `PM2.5` `44.14 → 26.96` µg/m³, `-38.9%`). Because HGBR predicts conditional target levels anchored to training years, it systematically **overpredicts** validation targets (`+3.15` to `+14.75` µg/m³ in ERA5; `+2.08` to `+24.53` µg/m³ at `site_5102`/`site_5106` in ICON).
2. **Error increases monotonically from 24h to 72h, where `rolling_mean_168h` outperforms HGBR:** As origin persistence decays at `48h`/`72h`, `rolling_mean_168h` naturally tracks the current year's local concentration level without historical bias. HGBR relies on `aq_roll_mean_168h` plus seasonal/station/weather splits that re-introduce training-era upward bias (and, in ICON `72h`, negative permutation importance on `aq_roll_mean_24h` and `month`).
3. **Matched-coverage effect at 24h:** HGBR predicts on `100.0%` of eligible targets, whereas `origin_persistence` has `78.08%`–`95.23%` coverage. When evaluated on the exact `24h` subset where `aq_origin_lag_0h` is non-null, HGBR's RMSE drops noticeably (e.g., ICON `site_5106` `PM10`: `29.438 → 24.421`, beating `origin_persistence`'s `25.662`).
4. **Missing origin AQ (`aq_origin_lag_0h IS NULL`) correlates with higher error:** Rows missing `aq_origin_lag_0h` have `+5.0` to `+10.5` µg/m³ higher RMSE than complete rows (`34.20` vs `26.16` in ERA5 `24h`; `32.41` vs `21.87` in ICON `24h`). Neither ERA5 `2024` nor ICON `2025` validation had `temperature_2m` nulls.

---

## 2. Full Validation Comparison vs. Best Baseline (36 Station-Level Groups)

| Protocol | Horizon | Station | Pollutant | HGBR RMSE | Best Baseline | Base RMSE | Abs Diff | % Imp | Beats? |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `era5_historical` | 24h | `site_5102` | `PM2.5` | 14.091 | `origin_persistence` | 14.507 | -0.416 | +2.87% | **True** |
| `era5_historical` | 24h | `site_5106` | `PM2.5` | 14.345 | `origin_persistence` | 12.786 | +1.560 | -12.20% | False |
| `era5_historical` | 24h | `site_5399` | `PM2.5` | 20.958 | `origin_persistence` | 20.971 | -0.013 | +0.06% | **True** |
| `era5_historical` | 24h | `site_5102` | `PM10` | 36.321 | `origin_persistence` | 38.517 | -2.195 | +5.70% | **True** |
| `era5_historical` | 24h | `site_5106` | `PM10` | 33.989 | `origin_persistence` | 35.060 | -1.072 | +3.06% | **True** |
| `era5_historical` | 24h | `site_5399` | `PM10` | 34.750 | `origin_persistence` | 34.306 | +0.444 | -1.29% | False |
| `era5_historical` | 48h | `site_5102` | `PM2.5` | 16.425 | `rolling_mean_168h` | 15.530 | +0.895 | -5.76% | False |
| `era5_historical` | 48h | `site_5106` | `PM2.5` | 16.404 | `rolling_mean_168h` | 14.277 | +2.127 | -14.90% | False |
| `era5_historical` | 48h | `site_5399` | `PM2.5` | 23.146 | `rolling_mean_168h` | 24.577 | -1.430 | +5.82% | **True** |
| `era5_historical` | 48h | `site_5102` | `PM10` | 41.736 | `rolling_mean_168h` | 43.519 | -1.783 | +4.10% | **True** |
| `era5_historical` | 48h | `site_5106` | `PM10` | 39.446 | `rolling_mean_168h` | 36.693 | +2.753 | -7.50% | False |
| `era5_historical` | 48h | `site_5399` | `PM10` | 41.085 | `origin_persistence` | 39.057 | +2.028 | -5.19% | False |
| `era5_historical` | 72h | `site_5102` | `PM2.5` | 16.574 | `rolling_mean_168h` | 15.644 | +0.930 | -5.95% | False |
| `era5_historical` | 72h | `site_5106` | `PM2.5` | 16.757 | `rolling_mean_168h` | 14.601 | +2.156 | -14.77% | False |
| `era5_historical` | 72h | `site_5399` | `PM2.5` | 25.311 | `rolling_mean_168h` | 24.976 | +0.335 | -1.34% | False |
| `era5_historical` | 72h | `site_5102` | `PM10` | 45.770 | `rolling_mean_168h` | 44.210 | +1.560 | -3.53% | False |
| `era5_historical` | 72h | `site_5106` | `PM10` | 41.366 | `rolling_mean_168h` | 37.454 | +3.912 | -10.45% | False |
| `era5_historical` | 72h | `site_5399` | `PM10` | 45.165 | `origin_persistence` | 43.057 | +2.108 | -4.90% | False |
| `icon_global_backtest` | 24h | `site_5102` | `PM2.5` | 10.900 | `origin_persistence` | 9.305 | +1.595 | -17.14% | False |
| `icon_global_backtest` | 24h | `site_5106` | `PM2.5` | 7.879 | `rolling_mean_168h` | 6.334 | +1.546 | -24.41% | False |
| `icon_global_backtest` | 24h | `site_5399` | `PM2.5` | 14.500 | `origin_persistence` | 13.846 | +0.654 | -4.72% | False |
| `icon_global_backtest` | 24h | `site_5102` | `PM10` | 28.968 | `rolling_mean_168h` | 27.870 | +1.097 | -3.94% | False |
| `icon_global_backtest` | 24h | `site_5106` | `PM10` | 29.438 | `origin_persistence` | 25.662 | +3.776 | -14.72% | False |
| `icon_global_backtest` | 24h | `site_5399` | `PM10` | 30.914 | `origin_persistence` | 32.355 | -1.441 | +4.45% | **True** |
| `icon_global_backtest` | 48h | `site_5102` | `PM2.5` | 14.014 | `rolling_mean_168h` | 9.940 | +4.074 | -40.99% | False |
| `icon_global_backtest` | 48h | `site_5106` | `PM2.5` | 11.410 | `rolling_mean_168h` | 6.099 | +5.311 | -87.07% | False |
| `icon_global_backtest` | 48h | `site_5399` | `PM2.5` | 16.546 | `seasonal_diurnal_climatology` | 14.945 | +1.601 | -10.71% | False |
| `icon_global_backtest` | 48h | `site_5102` | `PM10` | 33.392 | `rolling_mean_168h` | 28.687 | +4.705 | -16.40% | False |
| `icon_global_backtest` | 48h | `site_5106` | `PM10` | 33.792 | `rolling_mean_168h` | 27.658 | +6.134 | -22.18% | False |
| `icon_global_backtest` | 48h | `site_5399` | `PM10` | 34.750 | `seasonal_diurnal_climatology` | 33.648 | +1.102 | -3.28% | False |
| `icon_global_backtest` | 72h | `site_5102` | `PM2.5` | 15.384 | `rolling_mean_168h` | 10.183 | +5.201 | -51.08% | False |
| `icon_global_backtest` | 72h | `site_5106` | `PM2.5` | 13.612 | `rolling_mean_168h` | 6.270 | +7.341 | -117.08% | False |
| `icon_global_backtest` | 72h | `site_5399` | `PM2.5` | 17.550 | `seasonal_diurnal_climatology` | 14.945 | +2.606 | -17.43% | False |
| `icon_global_backtest` | 72h | `site_5102` | `PM10` | 34.893 | `rolling_mean_168h` | 29.443 | +5.451 | -18.51% | False |
| `icon_global_backtest` | 72h | `site_5106` | `PM10` | 36.870 | `rolling_mean_168h` | 27.838 | +9.031 | -32.44% | False |
| `icon_global_backtest` | 72h | `site_5399` | `PM10` | 37.172 | `seasonal_diurnal_climatology` | 33.648 | +3.525 | -10.48% | False |

- **Best groups:** `era5_historical | 48h | site_5399 | PM2.5` (`+5.82%`), `era5_historical | 24h | site_5102 | PM10` (`+5.70%`), `icon_global_backtest | 24h | site_5399 | PM10` (`+4.45%`).
- **Worst groups:** `icon_global_backtest | 72h | site_5106 | PM2.5` (`-117.08%`), `icon_global_backtest | 48h | site_5106 | PM2.5` (`-87.07%`), `icon_global_backtest | 72h | site_5102 | PM2.5` (`-51.08%`).

---

## 3. Station Bias, Horizon Progression, and Seasonal Residuals

### Systematic Bias (`prediction - aq_value`)
- **ERA5 (`2024` val):** Every single `(station, pollutant, horizon)` group exhibits positive mean bias:
  - `24h`: `+3.15` to `+5.67` µg/m³ (`PM2.5`); `+3.60` to `+9.23` µg/m³ (`PM10`).
  - `72h`: `+4.36` to `+6.95` µg/m³ (`PM2.5`); `+7.26` to `+14.75` µg/m³ (`PM10`).
- **ICON (`2025` val):** Strong positive bias at `site_5102` and `site_5106` (`+2.08` to `+6.22` µg/m³ `PM2.5`; `+6.93` to `+24.53` µg/m³ `PM10`), whereas `site_5399` is near-zero or slightly negative (`-0.97` to `+1.79` `PM2.5`; `-4.97` to `-1.37` `PM10`).

### Seasonal Error Breakdown (`season_code`: `0`=Winter DJF, `1`=Pre-Monsoon MAM, `2`=Monsoon JJAS, `3`=Post-Monsoon ON)
- **ERA5:** Winter (`0`) has the largest overprediction bias and RMSE (`24h` PM10: bias `+19.89`, RMSE `40.79`; `72h` PM10: bias `+33.21`, RMSE `55.59`; `72h` PM2.5: bias `+15.57`, RMSE `25.19`). Monsoon (`2`) has the lowest RMSE (`7.80`–`8.41` PM2.5; `25.01`–`28.16` PM10) and near-zero bias.
- **ICON:** Pre-Monsoon (`1`) and Monsoon (`2`) drive positive bias at `72h` (`+7.53` and `+2.40` PM2.5; `+10.46` and `+3.96` PM10), while Post-Monsoon (`3`) has the highest RMSE (`26.99` PM2.5, `53.52` PM10 at `72h`, `site_5399` only).

---

## 4. Validation Permutation Importance

**Method & Limitations:** Computed via `sklearn.inspection.permutation_importance` on **eligible validation rows only** (`scoring="neg_root_mean_squared_error"`, `n_repeats=5`, `max_samples=5000`, `random_state=42`, `n_jobs=1`). Values represent mean RMSE increase (in µg/m³) when a single feature is permuted. Limitations: correlated AQ lags/rolling features split importance among themselves, and negative values indicate features whose splits degraded validation RMSE relative to random permutation.

- **ERA5 `24h` `PM2.5` (`n_val=18,829`):** `aq_origin_lag_0h` (`1.081`), `aq_roll_mean_168h` (`0.896`), `aq_roll_mean_24h` (`0.734`), `surface_pressure` (`0.352`), `temperature_2m` (`0.226`), `cloud_cover` (`0.204`).
- **ERA5 `72h` `PM2.5` (`n_val=18,829`):** `aq_roll_mean_168h` (`1.279`), `aq_roll_std_72h` (`0.488`), `aq_roll_mean_72h` (`0.230`), `vpd_hpa` (`0.221`), `aq_roll_mean_24h` (`0.206`), `aq_roll_count_24h` (`0.205`).
- **ICON `24h` `PM2.5` (`n_val=11,253`):** `aq_roll_mean_24h` (`2.036`), `aq_origin_lag_0h` (`1.919`), `aq_roll_mean_168h` (`1.148`), `aq_roll_std_24h` (`0.257`), `aq_origin_lag_1h` (`0.257`).
- **ICON `72h` `PM2.5` (`n_val=11,253`):** `aq_roll_mean_168h` (`4.302`), `month_cos` (`0.764`), `station_id` (`0.495`), `cloud_cover` (`0.234`), while `aq_roll_mean_24h` (`-0.140`), `month` (`-0.113`), and `aq_origin_lag_0h` (`-0.071`) have **negative** importance.

---

## 5. ICON Train vs. Validation Distribution Shift

| Station | Pollutant | Train Mean (`2024`) | Val Mean (`2025`) | Mean Shift | Train p90 | Val p90 |
| --- | --- | --- | --- | --- | --- | --- |
| `site_5102` | `PM2.5` | 29.01 | 17.00 | **-41.4%** | 56.63 | 30.62 |
| `site_5106` | `PM2.5` | 26.96 | 12.21 | **-54.7%** | 52.33 | 21.30 |
| `site_5399` | `PM2.5` | 42.94 | 33.20 | -22.7% | 79.82 | 70.44 |
| `site_5102` | `PM10` | 96.04 | 68.83 | -28.3% | 174.75 | 110.64 |
| `site_5106` | `PM10` | 90.01 | 46.58 | **-48.2%** | 155.80 | 80.61 |
| `site_5399` | `PM10` | 88.55 | 87.07 | -1.7% | 149.00 | 158.87 |

Additionally, `site_5102` (`2025-09-01`) and `site_5106` (`2025-08-30`) end before Post-Monsoon/Winter 2025, concentrating their `val` rows in cleaner Monsoon months while `train` (`2024`) included full-year Winter peaks.

---

## 6. Missing Feature Values vs. Error

| Protocol | Horizon | `aq_origin_lag_0h` NULL? | `n` | MAE | RMSE | Bias |
| --- | --- | --- | --- | --- | --- | --- |
| `era5_historical` | 24h | False | 33,265 | 17.75 | 26.16 | +5.51 |
| `era5_historical` | 24h | True | 4,246 | 22.58 | 34.20 | +4.50 |
| `era5_historical` | 72h | False | 32,597 | 22.19 | 32.68 | +7.64 |
| `era5_historical` | 72h | True | 4,914 | 27.24 | 40.17 | +10.82 |
| `icon_global_backtest` | 24h | False | 20,280 | 14.98 | 21.87 | +0.61 |
| `icon_global_backtest` | 24h | True | 2,233 | 21.36 | 32.41 | +6.38 |
| `icon_global_backtest` | 72h | False | 19,325 | 19.00 | 27.57 | +3.23 |
| `icon_global_backtest` | 72h | True | 3,188 | 24.33 | 32.72 | +13.64 |

---

## 7. Recommendations for Next Experiment

1. **Predict residual / delta relative to `aq_roll_mean_168h` (or `aq_origin_lag_0h`)** rather than raw `aq_value`: anchoring predictions to the current 7-day rolling mean eliminates multi-year level drift (`+3` to `+25` µg/m³ bias) while letting weather/diurnal features model short-term departures.
2. **Apply stronger regularization / shallower trees for ICON (or fewer `max_iter` / `max_depth`)**: `max_iter=300` on 1 year of ICON training (`~18.7k` rows) overfits `2024` seasonal/station levels.
3. **Evaluate matched-coverage slices alongside full-coverage metrics** when comparing against `origin_persistence` (`73%`–`95%` coverage) so missing-origin gap periods do not obscure model skill on complete inputs.
