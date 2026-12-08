# Post-Test Error Diagnostics (Phase 09)

Read-only diagnostic analysis of the locked final test evaluation (`data/processed/final_evaluation/`). **No models were retrained or tuned, no frozen candidates were altered, and no prediction files were modified.**

> **ICON Single-Station Test Caveat:** `icon_global_backtest` `test` (`2026-01-01`–`2026-11-08`) contains **`site_5399` only** (`site_5102` ended `2025-09-01`; `site_5106` ended `2025-08-30`). `era5_historical` `test` (`2025-01-01`–`2026-11-08`) includes all `3` stations until `2025-09-01` and `site_5399` only thereafter (`~73%` of `ERA5` test rows).

---

## 1. Executive Findings

1. **ERA5 ML generalizes well across all horizons, while ICON ML loses to `rolling_mean_168h` at `48h`/`72h`:** On `era5_historical`, `abs_hgbr`, `res_ctrl`, and `aq_only` beat all baselines across `24h`/`48h`/`72h` (`PM10` and `PM2.5`, except `72h` `PM2.5` where `aq_only` `15.02` edges `rolling_mean_168h` `15.08`). On `icon_global_backtest` (`2026` `site_5399`), `rolling_mean_168h` beats both `res_ctrl` and `abs_hgbr` at `48h` and `72h`.
2. **Why `rolling_mean_168h` beats ICON ML at `48h`/`72h`:** ICON's `48h`/`72h` ML degradation is concentrated in **Winter (`Jan–Feb`)**—where `2026` `site_5399` `PM10` (`128.94` µg/m³) exceeded `2024` training (`107.48`) and both `abs_hgbr` (`-48.20` bias) and `res_ctrl` (`-31.30` bias) severely underpredicted—and **September (`month=9`, `PM2.5=4.55`)**, where `abs_hgbr` (`+15.46` bias) and `res_ctrl` (`+10.09` bias) failed to track the sharp clean-air drop.
3. **Extreme events (`>= p90`) drive `20.1%`–`39.3%` of total squared error:** All models underpredict top-decile peaks (`bias` `-10.82` to `-71.80`). On ERA5, ML models still outperform `rolling_mean_168h` on extremes; on ICON `72h`, `rolling_mean_168h` beats ML on extremes (`22.03` vs `26.71` `PM2.5`; `70.98` vs `80.90` `PM10`).
4. **Missing-reference gap periods are systematically harder:** In ERA5, the `0.72%`–`2.03%` of eligible test rows where `aq_roll_mean_168h IS NULL` have roughly **`2x` higher `abs_hgbr` RMSE** (`24.04` vs `11.99` on `24h` `PM2.5`; `46.40` vs `29.33` on `24h` `PM10`).

---

## 2. Error Distribution & Horizon Degradation (`matched_168h`, `ALL`)

| Protocol | Poll. | Hor. | Candidate | `n` | Bias | Med Err | p10 / p90 Err | p95 \|Err\| | Max \|Err\| | MAE | RMSE |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `era5` | `PM2.5` | `24h` | `abs_hgbr` | `18,141` | `+2.86` | `+2.62` | `-9.01 / +15.23` | `25.95` | `77.68` | `8.18` | `11.99` |
| `era5` | `PM2.5` | `24h` | `res_ctrl` | `18,141` | `+1.23` | `+1.30` | `-11.86 / +13.43` | `27.01` | `75.52` | `8.18` | `12.18` |
| `era5` | `PM2.5` | `48h` | `res_ctrl` | `18,031` | `+2.35` | `+2.28` | `-12.19 / +16.45` | `31.49` | `104.25` | `9.46` | `13.98` |
| `era5` | `PM2.5` | `72h` | `aq_only` | `17,911` | `+2.40` | `+2.75` | `-14.40 / +18.16` | `33.71` | `99.74` | `10.34` | `15.02` |
| `era5` | `PM2.5` | `72h` | `roll_168h` | `17,911` | `+0.47` | `+1.06` | `-17.16 / +15.44` | `34.56` | `98.69` | `10.15` | `15.08` |
| `era5` | `PM10` | `24h` | `abs_hgbr` | `17,928` | `+2.67` | `+4.15` | `-30.53 / +35.46` | `60.49` | `261.32` | `21.20` | `29.33` |
| `era5` | `PM10` | `24h` | `res_ctrl` | `17,928` | `+0.44` | `+2.59` | `-35.26 / +34.83` | `63.23` | `274.53` | `22.23` | `30.72` |
| `era5` | `PM10` | `72h` | `abs_hgbr` | `17,695` | `+2.23` | `+4.72` | `-37.30 / +39.52` | `70.47` | `294.22` | `24.78` | `33.99` |
| `era5` | `PM10` | `72h` | `res_ctrl` | `17,695` | `+0.45` | `+3.45` | `-41.77 / +38.70` | `72.86` | `301.29` | `25.65` | `35.18` |
| `icon` | `PM2.5` | `24h` | `abs_hgbr` | `7,019` | `+1.73` | `+4.10` | `-16.23 / +14.31` | `27.13` | `58.52` | `9.95` | `13.02` |
| `icon` | `PM2.5` | `24h` | `res_ctrl` | `7,019` | `+0.79` | `+1.76` | `-16.89 / +15.67` | `31.07` | `63.95` | `9.64` | `13.78` |
| `icon` | `PM2.5` | `48h` | `roll_168h` | `7,019` | `+0.42` | `+0.68` | `-17.55 / +17.83` | `32.23` | `76.14` | `10.18` | `14.74` |
| `icon` | `PM2.5` | `72h` | `roll_168h` | `7,019` | `+0.44` | `+0.83` | `-18.31 / +18.20` | `33.64` | `75.86` | `10.59` | `15.18` |
| `icon` | `PM10` | `24h` | `abs_hgbr` | `6,801` | `-3.43` | `+2.07` | `-46.19 / +30.09` | `65.96` | `194.51` | `23.59` | `32.02` |
| `icon` | `PM10` | `48h` | `roll_168h` | `6,801` | `+0.46` | `+2.68` | `-44.95 / +43.99` | `76.50` | `193.64` | `27.10` | `36.56` |
| `icon` | `PM10` | `72h` | `roll_168h` | `6,801` | `+0.54` | `+2.84` | `-44.46 / +45.32` | `76.50` | `192.78` | `27.52` | `36.96` |

- **Horizon Degradation:** MAE and RMSE increase monotonically from `24h` to `72h` for every candidate (`res_ctrl` ERA5 `PM2.5` RMSE `12.18 → 13.98 → 15.16`; `ICON` `PM2.5` `13.78 → 15.37 → 15.76`). Positive bias also grows with horizon in `PM2.5` (`+1.23 → +2.35 → +3.68` ERA5 `res_ctrl`).

---

## 3. Station-Level Test Breakdown (`era5_historical`, `matched_168h`)

- **`site_5102` (`2,119–2,347` rows, ends `2025-09-01`):** `abs_hgbr` and `res_ctrl` are closely matched and beat `rolling_mean_168h` (`24h` `PM2.5`: `abs` `8.63`, `res` `8.81`, `r168` `9.58`; `72h` `PM2.5`: `abs` `9.77`, `res` `9.60`, `r168` `10.18`).
- **`site_5106` (`2,342–2,514` rows, ends `2025-08-30`):** `res_ctrl` beats `abs_hgbr` on `24h`/`72h` `PM2.5` and `72h` `PM10` (`72h` `PM2.5`: `6.64` vs `7.30`, `bias` `+2.08` vs `+3.07`), though `rolling_mean_168h` (`6.27` `PM2.5`, `27.84` `PM10`) still wins `72h` at `site_5106`.
- **`site_5399` (`13,073–13,446` rows, `2025–2026`):** Drives `~73%` of ERA5 test volume. `abs_hgbr` leads `PM10` (`30.17` / `35.46` vs `res_ctrl` `31.90` / `37.14`), while `res_ctrl` has far lower bias (`+0.28` / `-0.12` vs `+2.91` / `+2.15`). At `72h` `PM2.5`, `rolling_mean_168h` (`16.77`) edges `res_ctrl` (`16.90`, `bias=+4.45`) and `abs_hgbr` (`17.34`, `bias=+6.28`).

---

## 4. Seasonal & Monthly Failure Analysis (ICON `48h`/`72h` vs. `rolling_mean_168h`)

- **Winter (`season_code=0`, Jan–Feb 2026):** `icon` `72h` `PM10` (`obs=128.94`): `abs_hgbr` (`62.00`, `bias=-48.20`) and `res_ctrl` (`51.78`, `bias=-31.30`) fail against `rolling_mean_168h` (`37.22`). `72h` `PM2.5` (`obs=61.49`): `abs` `22.13`, `res` `23.20` vs `r168` `19.27`. Because ICON was trained on `2024` only (`site_5399` Winter `PM10` `107.48`), it under-predicts `2026` winter peaks.
- **Monsoon / September (`season_code=2`, `month=9`):** In Sep 2026 (`PM2.5` `obs=4.55`), `abs_hgbr` (`15.98`, `bias=+15.46`) and `res_ctrl` (`11.05`, `bias=+10.09`) fail badly against `rolling_mean_168h` (`5.54`).
- **Pre-Monsoon (`season_code=1`) & Oct (`month=10`):** ICON ML models *do* beat `rolling_mean_168h` in `MAM` (`72h` `PM2.5`: `16.39` `res` vs `17.43` `r168`) and `Oct` (`20.24` `res` vs `23.75` `r168`), showing that failure is regime-specific rather than uniform.

---

## 5. Extreme Events (`>= p90`) & Missing-Reference Behavior

- **Top-Decile Extremes (`>= p90`):** Account for **`20.1%`–`37.8%`** of SSE in ERA5 and **`27.6%`–`39.3%`** in ICON, with negative bias (`-10.82` to `-71.80`) across all models. On ERA5, ML beats `rolling_mean_168h` on extremes (`24h` `PM2.5`: `abs` `17.33`, `res` `19.62` vs `r168` `23.62`); on ICON `72h`, `rolling_mean_168h` beats ML (`22.03` vs `26.71` `PM2.5`; `70.98` vs `80.90` `PM10`).
- **Missing-Reference (`aq_roll_mean_168h IS NULL`):** In ERA5 test (`131`–`366` rows), `abs_hgbr` RMSE roughly doubles on missing-reference gap rows (`24.04` vs `11.99` `24h` `PM2.5`; `46.40` vs `29.33` `24h` `PM10`), confirming that `98%`–`99.3%` residual coverage excludes intrinsically harder gap periods.

---

## 6. Recommendations for Future Experiments

1. **Multi-year / expanded ICON training (`2024–2025`):** Single-year (`2024`) ICON training lacks `site_5399` Post-Monsoon coverage and underfits `2026` Winter `PM10`; expanding ICON training as archive history grows should reduce seasonal bias.
2. **Horizon-aware feature selection & regularization:** Use `aq_only` / recency-weighted residual models for long-horizon (`72h`) `PM2.5`, and test stronger tree regularization (`max_depth` / `min_samples_leaf`) for `icon_global_backtest`.
3. **Fallback / hybrid handling for `aq_roll_mean_168h IS NULL`:** Pair residual HGBR with `abs_hgbr` fallback when `aq_roll_mean_168h` is missing to preserve `100%` operational coverage while explicitly flagging fallback predictions.
