"""Tests verifying CPU pandas, GPU cuDF (when available), and gap_score.py equivalence."""
import pandas as pd
import pytest

from app.data.census_loader import get_ward_census_map
from app.data.udise_loader import get_ward_udise_map
from app.scoring.gap_score import GapScoreInput, batch_compute_and_rank
from app.scoring.gap_score_rapids import (
    DEFAULT_POPULATION_FALLBACK,
    _build_supply_lookup,
    compute_dataframe_gap_scores,
    compute_gap_scores_rapids,
    is_cudf_gpu_available,
)


def _sample_submissions_df() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "submission_id": [f"s{i}" for i in range(12)],
            "theme": [
                "education", "education", "education",
                "water", "water",
                "sanitation", "sanitation",
                "health", "health",
                "roads", "roads", "roads",
            ],
            "ward_id": [
                "old_city", "old_city", "rajapuram",
                "riverside", "riverside",
                "old_city", "new_market",
                "green_valley", "green_valley",
                "gachibowli", "gachibowli", "madhapur",
            ],
            "urgency_score": [0.9, 0.7, 0.8, 0.85, 0.75, 0.6, 0.4, 0.95, 0.85, 0.5, 0.7, 0.6],
        }
    )


def test_cpu_dataframe_matches_gap_score_formula():
    df = _sample_submissions_df()
    weights = {"w1": 0.30, "w2": 0.20, "w3": 0.35, "w4": 0.15}
    df_results = compute_dataframe_gap_scores(df=df, df_lib=pd, weights=weights, limit=None)

    agg = (
        df.groupby(["theme", "ward_id"], observed=True)
        .agg(submission_count=("submission_id", "count"), mean_urgency=("urgency_score", "mean"))
        .reset_index()
    )
    census_map = get_ward_census_map()
    udise_map = get_ward_udise_map()
    pair_deficit, ward_pop, max_pop = _build_supply_lookup(census_map, udise_map)

    inputs = []
    for _, row in agg.iterrows():
        t = str(row["theme"])
        w = str(row["ward_id"])
        u = float(row["mean_urgency"])
        deficit = pair_deficit.get((t, w), round(u, 4))
        pop = ward_pop.get(w, DEFAULT_POPULATION_FALLBACK)
        inputs.append(
            (
                t,
                w,
                GapScoreInput(
                    citizen_volume=int(row["submission_count"]),
                    urgency_signal=u,
                    data_deficit=deficit,
                    population_affected=pop,
                    **weights,
                ),
            )
        )

    expected_ranked = batch_compute_and_rank(inputs, max_population=max_pop)
    expected_map = {(t, w): (res, rank) for t, w, res, rank in expected_ranked}

    assert len(df_results) == len(expected_ranked)
    for rank_idx, r in enumerate(df_results, start=1):
        exp_res, _ = expected_map[(r["theme"], r["ward_id"])]
        assert abs(r["gap_score"] - exp_res.gap_score) < 1e-6
        assert abs(r["citizen_volume_norm"] - exp_res.citizen_volume_norm) < 1e-6
        assert abs(r["urgency_norm"] - exp_res.urgency_norm) < 1e-6
        assert abs(r["data_deficit_norm"] - exp_res.data_deficit_norm) < 1e-6
        assert abs(r["population_norm"] - exp_res.population_norm) < 1e-6
        assert rank_idx <= len(df_results)


def test_cpu_dataframe_weight_renormalization():
    df = _sample_submissions_df()
    # Unnormalized weights summing to 2.0 should match normalized weights
    res_unnorm = compute_dataframe_gap_scores(
        df=df, df_lib=pd, weights={"w1": 0.60, "w2": 0.40, "w3": 0.70, "w4": 0.30}, limit=None
    )
    res_norm = compute_dataframe_gap_scores(
        df=df, df_lib=pd, weights={"w1": 0.30, "w2": 0.20, "w3": 0.35, "w4": 0.15}, limit=None
    )
    for r1, r2 in zip(res_unnorm, res_norm, strict=False):
        assert r1["theme"] == r2["theme"]
        assert r1["ward_id"] == r2["ward_id"]
        assert abs(r1["gap_score"] - r2["gap_score"]) < 1e-9


def test_rapids_cpu_fallback_on_parquet(tmp_path):
    parquet_file = tmp_path / "sample.parquet"
    _sample_submissions_df().to_parquet(parquet_file, index=False)

    results, used_gpu = compute_gap_scores_rapids(
        weights={"w1": 0.30, "w2": 0.20, "w3": 0.35, "w4": 0.15},
        use_gpu=True,
        data_path=str(parquet_file),
    )
    assert len(results) > 0
    if not is_cudf_gpu_available()[0]:
        assert used_gpu is False
        assert all(not r.accelerated for r in results)


@pytest.mark.skipif(
    not is_cudf_gpu_available()[0],
    reason="NVIDIA GPU with RAPIDS cuDF not available in this environment",
)
def test_gpu_cudf_matches_cpu_pandas_equivalence(tmp_path):
    import cudf  # type: ignore[import-not-found]

    parquet_file = tmp_path / "sample_gpu.parquet"
    _sample_submissions_df().to_parquet(parquet_file, index=False)

    weights = {"w1": 0.30, "w2": 0.20, "w3": 0.35, "w4": 0.15}
    cpu_df = pd.read_parquet(parquet_file)
    gpu_df = cudf.read_parquet(parquet_file)

    cpu_records = compute_dataframe_gap_scores(cpu_df, pd, weights, limit=None)
    gpu_records = compute_dataframe_gap_scores(gpu_df, cudf, weights, limit=None)

    assert len(cpu_records) == len(gpu_records)
    for c_row, g_row in zip(cpu_records, gpu_records, strict=False):
        assert c_row["theme"] == g_row["theme"]
        assert c_row["ward_id"] == g_row["ward_id"]
        assert abs(c_row["gap_score"] - g_row["gap_score"]) < 1e-6
