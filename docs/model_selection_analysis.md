# Cross-Experiment Synthesis & Model Candidate Selection (Phase 09)

Read-only synthesis of all five completed ERR modelling families evaluated strictly on chronological validation splits (`era5_historical` `2024`; `icon_global_backtest` `2025`). **No test splits or test predictions were accessed, no models were trained, and no existing experiment outputs were modified.**

---

## 1. Executive Findings

1. **Residual-target HGBR (`res_ctrl`) is the strongest general ML architecture:** Re-centering targets around `aq_roll_mean_168h` eliminates most multi-year positive bias (`+4.56 → +1.69` µg/m³ on ERA5 `24h` `PM2.5`), beats `abs_hgbr` on `28/36` matched station groups, and avoids `abs_hgbr`'s negative-`R²` collapse on shifted ICON stations (`site_5102`, `site_5106`).
2. **Recency weighting helps specifically on longer-horizon ERA5 `PM2.5`, not `PM10`:** On ERA5 `PM2.5` at `72h`, `hl_180d` cuts `ALL` RMSE by `+7.45%` (`18.281 → 16.918`, `R²` `0.293 → 0.395`, `bias` `+3.96 → +2.04`). On `PM10` (`24h`–`72h`) and `24h` `PM2.5`, unweighted `res_ctrl` remains strongest, and rolling windows (`24m`, `36m`) consistently underperform exponential recency weighting due to sample-size loss.
3. **Feature contributions differ by protocol and horizon:** `all_features` (`res_ctrl`) is strongest overall—especially on `icon_global_backtest`, where forecast weather at `valid_timestamp_ist` (`aq_weather`) consistently improves over `aq_only` (`72h` `PM10`: `39.045 → 37.013`). On ERA5 `PM2.5` at `48h`, `aq_only` (`16.404`, `bias=+0.83`) edges out `res_ctrl` (`16.953`, `bias=+3.44`) because origin-time ERA5 weather + temporal calendar splits add historical winter-spike bias.
4. **Simpler baselines remain essential benchmarks/fallbacks:** `origin_persistence` is competitive at `24h` when origin AQ is observed (`78%`–`95%` coverage), and `rolling_mean_168h` is `#1` on `9/12` ICON `site_5102`/`site_5106` combinations (`2025` `-41%` to `-55%` shift) with near-zero bias.

---

## 2. Data & Comparison Methodology (Pre-Test Audited)

- **Exact Row Keys:** All comparisons join on `(station_id, parameter_name, valid_timestamp_ist)` across `val.parquet` and `val_predictions.parquet` (filtered to `is_training_target_valid = TRUE AND is_primary_training_eligible = TRUE AND aq_value IS NOT NULL`).
- **Matched-168h Validation Subset (`n_m168`):** All residual HGBR variants (`res_ctrl`, recency `hl_180d/365d/730d`, rolling `24m/36m`, and all 6 ablation arms) plus `rolling_mean_168h` require `aq_roll_mean_168h IS NOT NULL`:
  - `era5_historical`: `n_m168 = 18,805` (`24h` `PM2.5`, `99.87%`), `18,803` (`48h`/`72h` `PM2.5`, `99.86%`), `18,682` (`24h` `PM10`, `100.00%`), `18,681` (`48h`/`72h` `PM10`, `99.99%`).
  - `icon_global_backtest`: `n_m168 = 11,122` / `11,012` / `10,892` (`24h`/`48h`/`72h` `PM2.5`, `98.84%` / `97.86%` / `96.79%`), `11,127` / `11,015` / `10,894` (`24h`/`48h`/`72h` `PM10`, `98.82%` / `97.82%` / `96.75%`).
- **Matched-Persistence Subset (`n_mpers`) at `24h`:** `origin_persistence` requires `aq_origin_lag_0h IS NOT NULL` (`n_mpers = 16,815` [`89.30%`] ERA5 `PM2.5`, `16,450` [`88.05%`] ERA5 `PM10`; `10,128` [`90.00%`] ICON `PM2.5`, `10,152` [`90.16%`] ICON `PM10`). Comparing on `n_mpers` reveals that ERA5 `24h` `res_ctrl` beats `origin_persistence` even on identical non-null rows (`14.464` vs `15.574` `PM2.5`; `33.530` vs `36.239` `PM10`), whereas on ICON `24h` `PM2.5` `origin_persistence` (`11.885`) beats both `abs_hgbr` (`12.368`) and `res_ctrl` (`12.641`) on the `90.00%` non-null subset.
- **Test-Split Isolation Verified:** All four experiment manifests record `evaluation_split = "val_only"` and `test_split_accessed = False`; none of `train_models.py`, `train_residual_models.py`, `train_recency_residual_models.py`, or `train_feature_ablation.py` reference `test.parquet` or `test_predictions.parquet`. **The reserved test split remains completely untouched.**

---

## 3. Model-Family & Recency/Ablation Synthesis

- **Baselines:** `origin_persistence` is strongest at `24h` (`ERA5` `PM2.5` `15.574` on `89.3%` cov; `ICON` `PM2.5` `11.885` on `89.9%` cov), while `rolling_mean_168h` dominates `48h` and `72h` (`ERA5` `PM10` `72h`: `41.689`, `bias=+0.59`; `ICON` `PM2.5` `48h`: `14.344`).
- **Absolute vs. Residual HGBR:** `res_ctrl` improves over `abs_hgbr` on `10/12` `ALL`-aggregate combinations (exceptions: `24h` `PM10` ERA5 `35.246` vs `35.074`, where `res_ctrl` still has lower MAE `25.172` vs `25.535` and `3.4x` lower bias `+1.79` vs `+6.18`; and ICON `24h`/`48h` where `abs_hgbr` is buoyed by `site_5399` while collapsing on `site_5106`).
- **Recency Weighting (ERA5):** `hl_180d` (`72h` `PM2.5`: `16.918`, `+7.45%`) and `hl_365d` (`48h` `PM2.5`: `16.662`, `+1.72%`) improve longer-horizon `PM2.5` by down-weighting `2019–2021` winter spikes. For `PM10`, `hl_730d` (`35.617` / `39.377` / `41.759`) trails unweighted `res_ctrl` (`35.246` / `39.055` / `41.083`) by `0.8%`–`1.6%` because `PM10` relies more on multi-year sample size.
- **Feature Ablations:** Removing weather (`aq_only`) hurts ICON (`24h` `PM2.5`: `13.191` vs `12.850` `aq_weather` vs `12.495` `res_ctrl`) and ERA5 `24h`, proving forecast weather adds real value in ICON. Conversely, removing ERA5 origin weather + temporal splits (`aq_only`) improves ERA5 `48h` `PM2.5` (`16.404` vs `16.953`).

---

## 4. Station-Level Robustness

- **ERA5 (`2024` val):** Improvements are broadly consistent across `site_5102` (`7,268–7,275`), `site_5106` (`7,456–7,563`), and `site_5399` (`3,950–3,974`). Notably, at `72h` `PM2.5` `hl_180d` is `#1` at `site_5399` (`23.177`) and `#2` at both `site_5102` (`14.888`) and `site_5106` (`14.714`).
- **ICON (`2025` val):** Strong station divergence: `site_5399` (`~57%` of rows, minimal `-1.7%` `PM10` shift) favors `abs_hgbr` (`#1`) and `res_ctrl` (`#2`), whereas `site_5102` and `site_5106` (`-28%` to `-55%` target shift, ending Aug/Sep 2025) favor `roll_168h` (`#1` on `9/12` groups) with `res_ctrl` close behind and `abs_hgbr` failing (`R² < 0`).

---

## 5. Candidate-Selection Matrix (`protocol × horizon × pollutant`, Matched-168h `ALL` Metrics)

| Protocol | Horizon | Pollutant | Best Baseline | Abs HGBR RMSE | Res Control RMSE | Best Recency RMSE | Best Ablation RMSE | **Overall Candidate** (Runner-Up) | Cand. RMSE / MAE / Bias / Cov | Station Consistency & Rationale |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `era5` | `24h` | `PM2.5` | `origin_pers.` (`15.574`*)| `15.823` | **`14.901`** | `hl_730d` (`15.045`) | `aq_only` (`15.110`) | **`res_ctrl`** (`hl_730d` / `aq_only`) | `14.901` / `10.311` / `+1.69` / `99.87%` | `#1` at `5102` & `5399`, `#2` at `5106`; lowest RMSE & strong R² (`0.530`). |
| `era5` | `48h` | `PM2.5` | `roll_168h` (`17.401`) | `18.005` | `16.953` | `hl_180d` (`16.659`) | **`aq_only`** (`16.404`) | **`aq_only`** (`hl_180d` / `hl_365d`) | `16.404` / `11.466` / `+0.83` / `99.86%` | Lowest RMSE, MAE, & bias (`+0.83`); `#1` at `5106` (`13.695`); `hl_180d` `#2` overall. |
| `era5` | `72h` | `PM2.5` | `roll_168h` (`17.667`) | `18.746` | `18.281` | **`hl_180d`** (`16.918`) | `aq_only` (`17.298`) | **`hl_180d`** (`aq_only` / `hl_365d`) | `16.918` / `11.900` / `+2.04` / `99.86%` | `+7.45%` over `res_ctrl`; `#1` at `5399`, `#2` at `5102` & `5106`. |
| `era5` | `24h` | `PM10` | `origin_pers.` (`36.239`*) | `35.074` | **`35.246`** | `hl_730d` (`35.617`) | `aq_weather` (`35.631`) | **`res_ctrl`** (`abs_hgbr`) | `35.246` / `25.172` / `+1.79` / `100.0%` | Lower MAE (`25.17` vs `25.54`) and `3.4x` lower bias (`+1.79` vs `+6.18`) than `abs_hgbr`. |
| `era5` | `48h` | `PM10` | `roll_168h` (`40.738`) | `40.698` | **`39.055`** | `hl_730d` (`39.377`) | `aq_weather` (`39.801`) | **`res_ctrl`** (`hl_730d`) | `39.055` / `28.405` / `+4.05` / `99.99%` | `#1` at `5102` & `5399`, `#2` at `5106` (within `0.03` of `hl_730d`). |
| `era5` | `72h` | `PM10` | `roll_168h` (`41.689`) | `43.934` | **`41.083`** | `hl_730d` (`41.759`) | `temporal_only` (`41.309`) | **`res_ctrl`** (`roll_168h`) | `41.083` / `30.024` / `+4.36` / `99.99%` | `#1` at `5102` & `5399`; `roll_168h` is a near-zero-bias (`+0.59`) runner-up. |
| `icon` | `24h` | `PM2.5` | `origin_pers.` (`11.885`*) | `12.269` | **`12.495`** | N/A | `aq_weather` (`12.850`) | **`res_ctrl`** (`origin_pers.` / `abs_hgbr`) | `12.495` / `8.420` / `-0.39` / `98.84%` | Strongest full-coverage ML (`98.84%`, bias `-0.39`), though `origin_pers.` (`11.885`) wins on its `90.00%` non-null subset. |
| `icon` | `48h` | `PM2.5` | `roll_168h` (`14.344`) | `14.192` | **`13.731`** | N/A | `aq_temporal` (`14.494`) | **`res_ctrl`** (`roll_168h`) | `13.731` / `9.306` / `-0.29` / `97.86%` | `#1` overall, near-zero bias (`-0.29`); `roll_168h` `#1` on `5102`/`5106`. |
| `icon` | `72h` | `PM2.5` | `roll_168h` (`15.007`) | `14.665` | **`14.146`** | N/A | `aq_weather` (`15.085`) | **`res_ctrl`** (`roll_168h`) | `14.146` / `9.715` / `+0.63` / `96.79%` | `#1` overall, low bias (`+0.63`); `roll_168h` `#1` on `5102`/`5106`. |
| `icon` | `24h` | `PM10` | `origin_pers.` (`30.244`*) | `29.909` | **`31.448`** | N/A | `aq_weather` (`32.015`) | **`res_ctrl`** (`abs_hgbr` / `origin_pers.`) | `31.448` / `22.960` / `-1.87` / `98.82%` | `abs_hgbr` wins `5399` only while failing `5106` (`+12.95` bias); `res_ctrl` is `#1` at `5106`. |
| `icon` | `48h` | `PM10` | `roll_168h` (`35.740`) | `33.981` | **`35.232`** | N/A | `aq_temporal` (`35.979`) | **`res_ctrl`** (`roll_168h` / `abs_hgbr`) | `35.232` / `25.926` / `-1.07` / `97.82%` | Consistent across stations without `abs_hgbr`'s `+19.27` bias on `5106`. |
| `icon` | `72h` | `PM10` | `roll_168h` (`36.828`) | `36.254` | **`35.264`** | N/A | `aq_temporal` (`36.736`) | **`res_ctrl`** (`roll_168h`) | `35.264` / `25.964` / `-0.13` / `96.75%` | `#1` overall with `-0.13` bias; `roll_168h` `#1` on `5102`/`5106`. |

*\*`origin_persistence` is evaluated on its smaller `73%`–`95%` non-null subset; all `roll_168h` `ALL` RMSEs are computed on the exact matched-168h subset from `val_predictions.parquet`.*

---

## 6. Recommended Final Candidate Pool

Keep a compact **4-model candidate pool** (plus the 2 non-ML baseline benchmarks) for user approval before any test evaluation:
1. **`res_ctrl` (`hist_gradient_boosting_residual`)** — Primary ML candidate across `ICON` (`24h`/`48h`/`72h`), `ERA5` `PM10` (`24h`/`48h`/`72h`), and `ERA5` `24h` `PM2.5`.
2. **`hl_180d` (`hist_gradient_boosting_residual_recency/hl_180d`)** — Primary candidate for `ERA5` `72h` `PM2.5` (and runner-up at `48h` `PM2.5`).
3. **`aq_only` (`hist_gradient_boosting_residual_ablation/aq_only`)** — Primary/parsimonious candidate for `ERA5` `48h` `PM2.5` (and runner-up at `72h` `PM2.5`).
4. **Baselines (`origin_persistence` at `24h`, `rolling_mean_168h` at `48h`/`72h`)** — Mandatory robustness benchmarks alongside `abs_hgbr` (as the original un-centered ML reference).

---

## 7. Unresolved Risks, Limitations & Proposed Final Evaluation Procedure

- **ICON `2026` Single-Station Test Limitation:** `icon_global_backtest` `2026` `test` contains **`site_5399` only** (`site_5102`/`5106` ended Aug/Sep 2025). On `site_5399` in `2025`, `abs_hgbr` beat `res_ctrl`, so **both** `res_ctrl` and `abs_hgbr` (plus baselines) must be evaluated on `2026` `site_5399` to avoid premature pruning.
- **Unclipped Negative Predictions & Missing-Ref Gaps:** Residual candidates leave `0.06%`–`3.25%` of targets `NULL` when `aq_roll_mean_168h` is missing and produce small counts of negative predictions (`143` across `12` `res_ctrl` val sets).
- **Proposed Final Test Evaluation Procedure (Once Approved):**
  1. Freeze the candidate pool above without retraining or tuning on `test`.
  2. Run one-shot inference on `test.parquet` for the frozen candidates only, preserving `NULL`s and unclipped predictions.
  3. Report `matched_subset` and `full_eligible` `RMSE`, `MAE`, `R²`, `mean_bias`, `coverage_pct`, and `negative_prediction_count` separately for `era5_historical` and `icon_global_backtest` (`site_5399` caveat highlighted).
