# Gap Score Formula Specification

The Gap Score in `backend/app/scoring/gap_score.py` and `backend/app/scoring/gap_score_rapids.py` is **deterministic** (zero LLM calls).

## Formula

For each `(theme, ward_id)` pair:

$$\text{GapScore}(t, w) = w_1 \cdot \text{volume\_norm}(t, w) + w_2 \cdot \text{urgency\_norm}(t, w) + w_3 \cdot \text{deficit\_norm}(t, w) + w_4 \cdot \text{population\_norm}(w)$$

Default weights: `w1 = 0.30`, `w2 = 0.20`, `w3 = 0.35`, `w4 = 0.15`. If `abs(sum - 1.0) > 0.01`, weights are renormalized by their sum.

## Component Normalizations

1. **`citizen_volume_norm`**: `min(1.0, volume / max_volume)` where `volume` is deduplication-weighted submission count (`1.0` per unique report, `0.3` per near-duplicate) for `(theme, ward_id)`.
2. **`urgency_norm`**: `clamp(mean_urgency, 0.0, 1.0)` across submissions in `(theme, ward_id)`.
3. **`data_deficit_norm`**: `min(1.0, max(0.0, data_deficit) / 3.0)` where `data_deficit` comes from `backend/app/scoring/deficit_calculators.py`:
   - `education`: `education_deficit(enrollment, school_capacity, nearest_school_km)`
   - `water`: `water_deficit(households_without_tap, total_households)`
   - `sanitation`: `sanitation_deficit(households_without_toilet, total_households)`
   - Other themes without ward-level supply data (`health` [NFHS pending], `roads`, `electricity`, `housing`, `employment`, `other`): `generic_deficit(mean_urgency)`.
4. **`population_norm`**: `min(1.0, population_affected / max_population)`.

## CPU vs GPU Equivalence

`compute_dataframe_gap_scores()` in `gap_score_rapids.py` executes the identical aggregation, deficit mapping, normalization, and sorting across `pandas` (CPU) and `cudf` (GPU). Verified against `batch_compute_and_rank()` across 100K–5M rows (`max_diff = 0.00e+00`).
