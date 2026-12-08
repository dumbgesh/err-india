# Recency-Weighting & Rolling-Window Experiment Plan (Phase 09)

Read-only experimental design for testing whether recency-weighted training or rolling training windows improve **Residual-Target `HistGradientBoostingRegressor`** generalization under temporal distribution shift. **No code was modified, no models were trained, and no test splits were accessed.**

---

## 1. Objective & Experimental Arms

Compare three approaches on `era5_historical` (prioritized) across `24h`, `48h`, and `72h` horizons and both pollutants (`PM2.5`, `PM10`):

1. **Control (Existing Residual HGBR):** Uniform weights (`w = 1.0`) across the full `train` split (`2019-06-03`–`2023-12-31`).
2. **Recency-Weighted Residual HGBR:** Full `train` split with exponential time-decay `sample_weight` for half-lives **`180d`**, **`365d`**, and **`730d`**.
3. **Rolling-Window Residual HGBR:** Uniform weights restricted strictly to the trailing **`24m`** (`2022-01-01`–`2023-12-31`) and **`36m`** (`2021-01-01`–`2023-12-31`) of `train`.

**ICON Global Assessment:** `icon_global_backtest` `train` spans only `12` months (`2024-01-02`–`2024-12-31`, `365.0` days). Consequently:
- Rolling `24m` and `36m` windows are **not applicable** to ICON without silently substituting a `12m` window (which equals the control) and must be **excluded** rather than substituted.
- Within a single `365`-day year, exponential decay (`180d`/`365d`) down-weights `Jan–Apr 2024` relative to `Oct–Dec 2024` (where `site_5399` already has `0` Post-Monsoon rows), distorting intra-year seasonal balance rather than multi-year drift. Thus, **ERA5 is prioritized** for the primary experiment; ICON may optionally be evaluated separately on `365d`/`730d` only as a secondary diagnostic.

---

## 2. Mathematical Formulation & Half-Life Rationale

For each eligible training row $i$ with target timestamp $t_i = \text{valid\_timestamp\_ist}_i$ and latest eligible training timestamp $t_{\max} = \max_{j \in \text{train}} t_j$:

$$\text{age}_i = \frac{t_{\max} - t_i}{86400\text{ s/day}}, \qquad \lambda = \frac{\ln 2}{\tau_{1/2}}, \qquad \tilde{w}_i = \exp(-\lambda \cdot \text{age}_i), \qquad w_i = \frac{\tilde{w}_i}{\frac{1}{N}\sum_{j=1}^{N} \tilde{w}_j}$$

- Normalized weights have $\text{mean}(w_i) = 1.0$, keeping `min_samples_leaf=50` and `l2_regularization=1.0` on a comparable effective scale to unweighted HGBR.
- Effective sample size is $N_{\text{eff}} = \frac{(\sum w_i)^2}{\sum w_i^2}$.

### Observed Training Weight Statistics (`era5_historical`, `24h`, `2019-06-04`–`2023-12-31`, `1671.4` days)

| Half-Life ($\tau_{1/2}$) | $\lambda$ ($\text{day}^{-1}$) | `PM2.5` ($N=77,824$) $w_{\min}$ / $w_{\max}$ / $N_{\text{eff}}$ | `PM10` ($N=71,245$) $w_{\min}$ / $w_{\max}$ / $N_{\text{eff}}$ | Interpretation |
| --- | --- | --- | --- | --- |
| **`180d`** | `0.003851` | `0.009` / `5.550` / `26,876` (`34.5%`) | `0.008` / `5.140` / `26,228` (`36.8%`) | Aggressive decay; `2019–2020` nearly zeroed, but upweights late-2023 vs. early-2023 (`~4x`). |
| **`365d`** | `0.001899` | `0.124` / `2.973` / `48,242` (`62.0%`) | `0.119` / `2.848` / `44,588` (`62.6%`) | Balanced multi-year decay; halves weight every 12 months while retaining `~62%` $N_{\text{eff}}$. |
| **`730d`** | `0.000950` | `0.382` / `1.867` / `66,351` (`85.3%`) | `0.375` / `1.832` / `60,475` (`84.9%`) | Mild decay; retains `~85%` $N_{\text{eff}}$ while gently down-weighting `2019–2020`. |

---

## 3. Rolling-Window Definitions & Coverage Check (`era5_historical`)

Using `valid_timestamp_ist >= CAST(? AS TIMESTAMP)` strictly within `train.parquet` (ending `2023-12-31 23:00:00`):

- **`24m` Window (`2022-01-01 00:00:00`+):**
  - `PM2.5`: `38,595` rows (`site_5102`: `13,206`, `site_5106`: `11,965`, `site_5399`: `13,424`; all `4` seasons present at every station, min `2,295` rows/station-season).
  - `PM10`: `37,320` rows (`site_5102`: `11,861`, `site_5106`: `11,857`, `site_5399`: `13,602`; all `4` seasons present at every station, min `2,265` rows/station-season).
- **`36m` Window (`2021-01-01 00:00:00`+):**
  - `PM2.5`: `57,990` rows (`site_5102`: `19,824`, `site_5106`: `19,627`, `site_5399`: `18,539`; all `4` seasons present at every station, min `3,304` rows/station-season).
  - `PM10`: `52,108` rows (`site_5102`: `13,725`, `site_5106`: `19,575`, `site_5399`: `18,808`; all `4` seasons present at every station, min `2,980` rows/station-season).

**Coverage Risk Rule:** Before fitting any rolling-window model, assert that all `3` training stations and all `4` `season_code`s have at least `500` eligible rows (`min` observed is `2,265`). Fail clearly rather than silently substituting a wider window.

---

## 4. Controls, Leakage Prevention & Model Configuration

- **Target & Predictors:** Unchanged from `src/models/train_residual_models.py` (`residual_target = aq_value - aq_roll_mean_168h`; `38` numeric predictors + train-fitted `station_id` at index `38`; `aq_roll_mean_168h` excluded from predictors; native `NaN`s preserved; unclipped reconstruction).
- **HGBR Hyperparameters:** Identical across all arms (`max_iter=300`, `learning_rate=0.05`, `max_leaf_nodes=31`, `min_samples_leaf=50`, `l2_regularization=1.0`, `early_stopping=False`, `random_state=42`, `categorical_features=[38]`).
- **Training Eligibility & Weights:** Fit `station_mapping` and normalized `sample_weight` strictly on eligible `train` rows with non-null `aq_roll_mean_168h`. Pass `model.fit(X_train, y_train_res, sample_weight=w_train)`.
- **Strict Non-Leakage:** Validation (`2024`) timestamps/targets are never used to compute `t_max`, `age_days`, or weight normalization. `test.parquet` is never accessed.

---

## 5. Evaluation Methodology & Output Structure

- **Evaluation Scope:** Validation split (`val.parquet`) only. Compare all `5` ERA5 variants (`hl_180d`, `hl_365d`, `hl_730d`, `roll_24m`, `roll_36m`) against:
  1. Residual HGBR Control (`hist_gradient_boosting_residual`)
  2. Absolute HGBR (`hist_gradient_boosting`)
  3. Best Baseline (`baseline_results`)
- **Matched Subset & Metrics:** Compute both `full_eligible` and `matched_subset` (exact row intersection where residual, absolute, and best-baseline predictions are all non-null), reporting `coverage_pct`, `RMSE`, `MAE`, `R²`, `mean_bias`, and `negative_prediction_count` at station-level and `ALL` aggregate.
- **Proposed Output Directory (Isolated):** `data/processed/ml_experiments/hist_gradient_boosting_residual_recency/`
  - `models/{variant}/{protocol}/lead_{24,48,72}h/{pm25,pm10}_hgbr.joblib` (`30` ERA5 models = `5` variants × `3` horizons × `2` pollutants)
  - `predictions/{variant}/{protocol}/lead_{24,48,72}h/val_predictions.parquet`
  - `val_metrics.csv` and `experiment_manifest.json` (recording $t_{\max}$, $\lambda$, $N_{\text{eff}}$, window cutoffs, row counts, and SHA-256 checksums).

---

## 6. Required Tests (`tests/test_recency_weighting.py`)

1. Weight formula & normalization (`mean(w) == 1.0`, monotonic decay with `age_days`, `N_eff` bounds).
2. Train-only `t_max` & weight computation (mutating validation timestamps cannot alter training weights).
3. Rolling-window date cutoff & station/season coverage guard (fails if any station/season is missing, never silently widens window).
4. `sample_weight` determinism and compatibility with `HistGradientBoostingRegressor` + native `NaN`s.
5. Matched-subset row consistency, SHA-256 manifest integrity, and `test_split_accessed == False`.
