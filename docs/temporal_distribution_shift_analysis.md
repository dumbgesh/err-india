# Temporal Distribution Shift and Model Generalization Analysis (Phase 09)

Read-only investigation of temporal distribution shifts across `era5_historical` (`train` 2019–2023 vs. `val` 2024) and `icon_global_backtest` (`train` 2024 vs. `val` 2025), and their impact on Absolute-target HGBR vs. Residual-target HGBR generalization. **No test splits were accessed, no models were retrained, and no datasets or artifacts were modified.**

---

## 1. Executive Findings

1. **Non-stationary AQ decline across years is the primary driver of ERA5 validation bias:** Across all 6 `(station, pollutant)` pairs in `era5_historical`, mean concentrations fell `-10.5%` to `-38.9%` from `2019–2023` to `2024` (with `PSI` `0.259`–`0.709`, `KS` `0.107`–`0.247`), while ERA5 weather features remained stable (`PSI <= 0.044`).
2. **ICON suffers from a compound target + weather + station-composition shift:** In `icon_global_backtest`, `site_5106` `PM2.5` fell `-54.7%` (`PSI=1.404`, `KS=0.444`) and `PM10` fell `-48.3%` (`PSI=1.508`, `KS=0.451`) from `2024` to `2025`, while `site_5102` and `site_5106` stopped by `2025-09-01` and `site_5399` had zero Post-Monsoon (`season_code=3`) rows in `2024` training. Consequently, ICON `val` (`2025`) is heavily skewed toward Monsoon/Post-Monsoon (`month` `PSI=1.609`; `wind_speed_10m` `SMD=+0.820`, `PSI=0.614`; `temperature_2m` `PSI=0.681`).
3. **Residual-target HGBR reduces shift sensitivity and cuts Winter/seasonal bias, but does not eliminate horizon drift:** Re-centering targets around `aq_roll_mean_168h` cuts ERA5 `24h` `PM2.5` January bias from `+14.64` to `+4.28` µg/m³ (`RMSE` `21.41 → 16.68`) and outperforms Absolute HGBR on `28/36` matched station groups (`20/36` vs. best baseline). However, at `72h`, ERA5 `PM2.5` January bias rises back to `+15.01` µg/m³ because `y(t) - roll_168h(t-72h)` still carries seasonal mean-reversion patterns learned from higher-amplitude training winters.
4. **Recommended next experiment:** Test **recency-weighted / expanding-window training** (with `early_stopping` or tuned shallower trees for ICON) combined with **residual-target HGBR**, evaluated chronologically.

---

## 2. Target Distribution Shifts (Eligible Rows, `24h` Split)

### `era5_historical`: `train` (`2019-06-03`–`2023-12-31`) vs. `val` (`2024-01-01`–`2024-12-31`)

| Station | Pollutant | `n` (Train / Val) | Mean (Train → Val, %Δ) | Median (Train → Val, %Δ) | Std (Train → Val) | p10 → p90 (Train / Val) | SMD | PSI | KS |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `site_5102` | `PM2.5` | `28,670 / 7,268` | `36.94 → 29.01` (`-21.5%`) | `28.60 → 23.71` (`-17.1%`) | `29.10 → 19.29` | `6.2–82.0` / `9.9–56.6` | `-0.321` | `0.409` | `0.170` |
| `site_5106` | `PM2.5` | `30,424 / 7,563` | `44.14 → 26.96` (`-38.9%`) | `31.88 → 22.95` (`-28.0%`) | `36.29 → 18.31` | `8.3–96.3` / `8.1–52.3` | `-0.597` | `0.705` | `0.247` |
| `site_5399` | `PM2.5` | `19,141 / 3,998` | `57.05 → 42.94` (`-24.7%`) | `46.25 → 36.92` (`-20.2%`) | `42.79 → 27.11` | `10.8–118.7` / `15.0–79.8` | `-0.394` | `0.410` | `0.184` |
| `site_5102` | `PM10` | `21,546 / 7,275` | `107.30 → 96.04` (`-10.5%`) | `90.47 → 83.19` (`-8.0%`) | `77.83 → 54.70` | `26.1–215.9` / `38.5–174.8` | `-0.167` | `0.259` | `0.107` |
| `site_5106` | `PM10` | `30,658 / 7,457` | `108.73 → 90.01` (`-17.2%`) | `93.48 → 79.40` (`-15.1%`) | `71.02 → 47.83` | `30.4–207.0` / `40.5–155.8` | `-0.309` | `0.301` | `0.152` |
| `site_5399` | `PM10` | `19,490 / 3,950` | `112.11 → 88.55` (`-21.0%`) | `96.10 → 81.84` (`-14.8%`) | `82.08 → 45.99` | `21.4–227.7` / `37.0–149.0` | `-0.354` | `0.709` | `0.211` |

### `icon_global_backtest`: `train` (`2024-01-01`–`2024-12-31`) vs. `val` (`2025-01-01`–`2025-12-31`)

| Station | Pollutant | `n` (Train / Val) | Mean (Train → Val, %Δ) | Median (Train → Val, %Δ) | Std (Train → Val) | p10 → p90 (Train / Val) | SMD | PSI | KS |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `site_5102` | `PM2.5` | `7,268 / 2,217` | `29.01 → 17.00` (`-41.4%`) | `23.71 → 14.76` (`-37.7%`) | `19.29 → 10.44` | `9.9–56.6` / `7.0–30.6` | `-0.774` | `0.665` | `0.327` |
| `site_5106` | `PM2.5` | `7,563 / 2,562` | `26.96 → 12.21` (`-54.7%`) | `22.95 → 10.64` (`-53.6%`) | `18.31 → 7.32` | `8.1–52.3` / `5.3–21.3` | `-1.058` | `1.404` | `0.444` |
| `site_5399` | `PM2.5` | `3,998 / 6,474` | `42.94 → 33.20` (`-22.7%`) | `36.92 → 23.04` (`-37.6%`) | `27.11 → 24.63` | `15.0–79.8` / `11.3–70.4` | `-0.376` | `0.244` | `0.223` |
| `site_5102` | `PM10` | `7,275 / 2,386` | `96.04 → 68.83` (`-28.3%`) | `83.19 → 66.77` (`-19.7%`) | `54.70 → 33.85` | `38.5–174.8` / `27.0–110.6` | `-0.598` | `0.493` | `0.238` |
| `site_5106` | `PM10` | `7,457 / 2,468` | `90.01 → 46.58` (`-48.3%`) | `79.40 → 40.00` (`-49.6%`) | `47.83 → 29.77` | `40.5–155.8` / `20.0–80.6` | `-1.090` | `1.508` | `0.451` |
| `site_5399` | `PM10` | `3,950 / 6,406` | `88.55 → 87.07` (`-1.7%`) | `81.84 → 75.10` (`-8.2%`) | `45.99 → 49.74` | `37.0–149.0` / `31.6–158.9` | `-0.031` | `0.046` | `0.062` |

### Seasonal Target Shifts (`season_code`: `0`=DJF, `1`=MAM, `2`=JJAS, `3`=ON)
- **ERA5:** Largest drops occur in **Winter (`0`)**: `PM2.5` `-48.0%` (`site_5102`), `-51.6%` (`site_5106`), `-38.2%` (`site_5399`); `PM10` `-33.6%` to `-39.8%`. Monsoon (`2`) is mixed (`+28.9%` at `site_5102` `PM2.5`, `-29.8%` at `site_5106` `PM2.5`). Note `site_5399` has `0` eligible rows in Post-Monsoon (`3`) in `2024` `val`.
- **ICON:** `site_5102` and `site_5106` have `0` rows in `season_code=0` and `3` in `2025` `val` (ending `2025-09-01` / `2025-08-30`), while `site_5399` has `0` rows in `season_code=3` in `2024` `train` (`1,401`–`1,406` rows in `2025` `val`).

---

## 3. Feature Distribution Shifts (`train` vs. `val` at `24h`)

- **ERA5:** AQ rolling/lag features shifted modestly (`aq_roll_mean_168h`: `75.90 → 61.70`, `SMD=-0.277`, `PSI=0.182`, `KS=0.109`; `aq_roll_mean_72h`: `PSI=0.138`; `aq_origin_lag_0h`: `PSI=0.091`, null rate `12.72% → 11.32%`). All ERA5 meteorological features were stationary (`PSI <= 0.044`, `0.00%` nulls).
- **ICON:** Severe meteorological + calendar shifts occurred alongside AQ shifts due to `2024-01` weather nulls (`6.19%` train vs. `0.00%` val) and `2025` Monsoon dominance (`site_5399` shares `~57%` of `val` rows vs. `~21%` of `train`):
  - `month`: `5.90 → 6.97` (`PSI=1.609`, `KS=0.266`)
  - `temperature_2m`: `27.65 → 27.90` (`PSI=0.681`, `KS=0.177`)
  - `wind_speed_10m`: `6.98 → 11.95` (`SMD=+0.820`, `PSI=0.614`, `KS=0.284`)
  - `relative_humidity_2m`: `71.63 → 78.58` (`SMD=+0.459`, `PSI=0.477`)
  - `wind_v`: `0.02 → 4.29` (`SMD=+0.577`, `PSI=0.461`)
  - `vpd_hpa`: `11.28 → 8.36` (`SMD=-0.394`, `PSI=0.407`)
  - `surface_pressure`: `1004.37 → 1002.01` (`SMD=-0.592`, `PSI=0.406`)
  - `aq_roll_mean_168h`: `61.57 → 50.46` (`PSI=0.159`, null rate `0.38% → 1.17%`)

---

## 4. Prediction Behavior: Absolute vs. Residual HGBR

- **ERA5 Monthly Bias (`PM2.5`, matched subset):**
  - `24h`: Absolute HGBR exhibits strong positive bias in Winter (`Jan: +14.64`, `Feb: +10.75`, `Dec: +9.05`). Residual HGBR cuts these to `+4.28`, `+4.53`, and `+3.60` (reducing Jan `RMSE` from `21.41` to `16.68`).
  - `72h`: Residual HGBR still outperforms Absolute HGBR (`2.48%`–`6.49%` lower `ALL` `RMSE`), but Winter positive bias returns (`Jan: +15.01` vs. `+19.21`; `Dec: +9.39` vs. `+12.83`), showing that `72h` residual targets still reflect training-era winter spikes.
- **ICON Monthly Bias (`PM2.5`, matched subset):**
  - Spring/Monsoon (`Apr: +8.02 → +5.30` at `24h`, `+16.03 → +8.36` at `72h`) shows strong bias reduction from Residual HGBR.
  - Late-year Post-Monsoon (`Nov`–`Dec`, `site_5399` only) shows **negative** bias in both models (`24h` Nov: `-14.89` Abs, `-10.23` Res) because `site_5399` had zero Oct–Nov (`season_code=3`) observations in `2024` `train`.
- **Shift Sensitivity:** Residual HGBR beats Absolute HGBR on **`28/36`** matched station groups and beats the best baseline on **`20/36`** (vs. `7/36` for Absolute HGBR), proving that removing the `aq_roll_mean_168h` baseline substantially mitigates multi-year mean shift.

---

## 5. Statistical Metric Limitations

- **Standardized Mean Difference (SMD):** Summarizes location shift in pooled-SD units, but misses variance compression (`std` halved at `site_5106` `PM2.5`) and multi-modal seasonal skew.
- **Population Stability Index (PSI):** Sensitive to binning choice (`10` train quantiles) and small-bin clipping (`1e-4`); high PSI on `month` (`1.609`) reflects station-dropout composition rather than physical climate change.
- **Kolmogorov–Smirnov (KS):** With `n > 3,900`–`30,000`, trivial shifts are statistically significant (`p < 1e-6`), so KS magnitude (`0.06`–`0.45`)—not p-value—must guide practical interpretation.

---

## 6. Feasibility of Training-Window & Calibration Strategies

| Strategy | Why It Might Help | Potential Disadvantages | Data & Leakage Rules | Chronological Evaluation |
| --- | --- | --- | --- | --- |
| **1. Expanding Training Window** | Maximizes sample size (`2019–2024` for `2025` val) and restores missing `site_5399` Post-Monsoon coverage for ICON. | Older `2019–2021` high-pollution years still anchor absolute targets unless combined with residual targets or recency weights. | Fit strictly on `t <= val_start`; requires matching weather source (`ERA5` spans `2019–2026`, `ICON` starts `2024-01`). | Walk-forward annual folds (`2023`, `2024`, `2025` val) on `ERA5`; `2024–2025` expanding for `2026` only if multi-station exists. |
| **2. Rolling Training Window** | Drops stale high-pollution `2019–2021` regimes (e.g., last 24 months only). | Halves training data; risks missing rare seasonal events if a station had an outage in the window. | Strict cutoff `t in [val_start - W, val_start)`; no future leakage. | Compare `W = 12m, 24m, 36m` across `2023`, `2024`, `2025` ERA5 validation years. |
| **3. Recency-Weighted Training** | Retains all historical weather-AQ relationships while down-weighting older pollution regimes (`sample_weight = exp(-λ * age_years)`). | Adds decay-rate hyperparameter `λ`; effective sample size shrinks if `λ` is too large. | Compute `sample_weight` strictly from `train` timestamps (`val_start - valid_timestamp_ist`). | Grid-check `λ` on ERA5 `2024` val alongside residual-target HGBR. |
| **4. Seasonal / Post-Hoc Calibration** | Corrects systematic Winter (`season_code=0`) positive bias or station offset. | Cannot fix missing-season regimes (e.g. `site_5399` Nov) and can overfit if fit on small recent windows. | Fit bias/linear calibration strictly on a held-out chronological sub-fold (never `val` itself). | Nested chronological split (`train_fit` → `cal_fit` → `val`). |
| **5. Residual-Target Modelling (Current)** | Directly removes multi-year mean shift (`28/36` better than Abs HGBR, `20/36` better than best baseline). | `0.06%`–`3.23%` missing `aq_roll_mean_168h` coverage; `72h` residuals still retain seasonal bias. | Zero leakage (`aq_roll_mean_168h` at `t_origin`). | Already validated; pair with recency weighting & tuned regularization next. |

---

## 7. Recommended Next Experiment

Combine **Residual-Target HGBR** with **Recency-Weighted Training** (plus a **Rolling 24–36 Month Window** comparison) on `era5_historical`, and test **stronger regularization / lower `max_iter` with chronological early-stopping** (e.g., last 20% of `train` chronologically, not random) on `icon_global_backtest`—all evaluated strictly on `val` before touching `test`.

---

## 8. Limitations

- `site_5102` (`2025-09-01`) and `site_5106` (`2025-08-30`) end mid-2025, conflating temporal shift with station-composition shift in `icon_global_backtest` `val`.
- All findings are restricted to `train` and `val` splits (`test` remains untouched).
