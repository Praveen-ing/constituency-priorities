"""
NVIDIA RAPIDS-accelerated Gap Score computation.

This module is the DataFrame twin of `gap_score.py` and executes the exact same
deterministic Gap Score normalization and weighted formula over large Parquet
datasets (e.g., 5M synthetic benchmark rows) using either `cudf` (NVIDIA GPU)
or `pandas` (CPU fallback / benchmark mode).

Architecture rule (AGENTS.md): gap_score_rapids.py is DETERMINISTIC.
No LLM calls inside it.
"""
from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass
from typing import Any

import pandas as pd

from app.data.census_loader import get_ward_census_map
from app.data.udise_loader import get_ward_udise_map
from app.scoring.deficit_calculators import (
    education_deficit,
    sanitation_deficit,
    water_deficit,
)

logger = logging.getLogger(__name__)

DATA_PATH = os.path.join(os.path.dirname(__file__), "..", "..", "data", "submissions_5m.parquet")
DEFAULT_POPULATION_FALLBACK = 45000


@dataclass
class AcceleratedResult:
    theme: str
    ward_id: str
    gap_score: float
    citizen_volume_norm: float
    urgency_norm: float
    data_deficit_norm: float
    population_norm: float
    population_affected: int
    submission_count: int
    mean_urgency: float
    elapsed_ms: int
    load_ms: int
    compute_ms: int
    accelerated: bool  # True = cuDF GPU, False = pandas CPU


def is_cudf_gpu_available() -> tuple[bool, str | None]:
    """
    Check whether NVIDIA RAPIDS cuDF and an active CUDA GPU are available.
    Returns (available, cudf_version_or_reason).
    """
    try:
        import cudf  # type: ignore[import-not-found]

        # Smoke-check real GPU execution (fails cleanly if no CUDA device is active)
        _ = int(cudf.Series([1, 2, 3]).sum())
        return True, getattr(cudf, "__version__", "unknown")
    except Exception as exc:
        return False, str(exc)


def _renormalize_weights(weights: dict[str, float]) -> tuple[float, float, float, float]:
    w1 = float(weights.get("w1", 0.30))
    w2 = float(weights.get("w2", 0.20))
    w3 = float(weights.get("w3", 0.35))
    w4 = float(weights.get("w4", 0.15))
    weight_sum = w1 + w2 + w3 + w4
    if weight_sum > 0 and abs(weight_sum - 1.0) > 0.01:
        w1 /= weight_sum
        w2 /= weight_sum
        w3 /= weight_sum
        w4 /= weight_sum
    return w1, w2, w3, w4


def _build_supply_lookup(
    census_map: dict[str, dict[str, Any]],
    udise_map: dict[str, dict[str, Any]],
) -> tuple[dict[tuple[str, str], float], dict[str, int], int]:
    """
    Build deterministic (theme, ward_id) -> data_deficit and ward_id -> population maps
    using the same Census/UDISE+ deficit calculators as the live scoring pipeline.
    """
    ward_pop: dict[str, int] = {
        wid: int(c["total_population"]) for wid, c in census_map.items()
    }
    max_population = max(ward_pop.values(), default=DEFAULT_POPULATION_FALLBACK)

    pair_deficit: dict[tuple[str, str], float] = {}
    for wid, c in census_map.items():
        total_hh = int(c["households"])
        without_water = max(0, total_hh - int(c["households_with_water"]))
        without_toilet = max(0, total_hh - int(c["households_with_toilet"]))
        pair_deficit[("water", wid)] = water_deficit(without_water, total_hh)
        pair_deficit[("sanitation", wid)] = sanitation_deficit(without_toilet, total_hh)

    for wid, u in udise_map.items():
        pair_deficit[("education", wid)] = education_deficit(
            enrollment=int(u["total_enrollment"]),
            school_capacity=int(u["student_capacity"]),
        )

    return pair_deficit, ward_pop, max_population


def compute_dataframe_gap_scores(
    df: Any,
    df_lib: Any,
    weights: dict[str, float],
    census_map: dict[str, dict[str, Any]] | None = None,
    udise_map: dict[str, dict[str, Any]] | None = None,
    limit: int | None = 20,
) -> list[dict[str, Any]]:
    """
    Execute the deterministic Gap Score aggregation and normalization over a DataFrame
    (either `pandas.DataFrame` or `cudf.DataFrame`), matching `gap_score.py` exactly.
    """
    w1, w2, w3, w4 = _renormalize_weights(weights)
    c_map = census_map if census_map is not None else get_ward_census_map()
    u_map = udise_map if udise_map is not None else get_ward_udise_map()
    pair_deficit, ward_pop, max_population = _build_supply_lookup(c_map, u_map)

    try:
        agg = (
            df.groupby(["theme", "ward_id"], observed=True)
            .agg(
                submission_count=("submission_id", "count"),
                mean_urgency=("urgency_score", "mean"),
            )
            .reset_index()
        )
    except TypeError:
        agg = (
            df.groupby(["theme", "ward_id"])
            .agg(
                submission_count=("submission_id", "count"),
                mean_urgency=("urgency_score", "mean"),
            )
            .reset_index()
        )

    if len(agg) == 0:
        return []

    # Cast categoricals/floats cleanly so both pandas and cuDF behave identically
    agg["theme"] = agg["theme"].astype(str)
    agg["ward_id"] = agg["ward_id"].astype(str)
    agg["mean_urgency"] = agg["mean_urgency"].astype("float64")

    # Build deterministic supply-deficit & population reference columns for all grouped pairs
    theme_list = agg["theme"].to_arrow().to_pylist() if hasattr(agg["theme"], "to_arrow") else agg["theme"].tolist()
    ward_list = agg["ward_id"].to_arrow().to_pylist() if hasattr(agg["ward_id"], "to_arrow") else agg["ward_id"].tolist()
    urg_list = agg["mean_urgency"].to_arrow().to_pylist() if hasattr(agg["mean_urgency"], "to_arrow") else agg["mean_urgency"].tolist()

    deficits: list[float] = []
    populations: list[int] = []
    for theme_val, ward_val, urg_val in zip(theme_list, ward_list, urg_list, strict=False):
        if (theme_val, ward_val) in pair_deficit:
            deficits.append(float(pair_deficit[(theme_val, ward_val)]))
        else:
            deficits.append(round(float(urg_val), 4))
        populations.append(int(ward_pop.get(ward_val, DEFAULT_POPULATION_FALLBACK)))

    agg["data_deficit"] = df_lib.Series(deficits, dtype="float64")
    agg["population_affected"] = df_lib.Series(populations, dtype="int64")

    # Exact gap_score.py normalizations:
    # 1. citizen_volume_norm = min(1.0, volume / max_volume)
    max_volume = int(agg["submission_count"].max())
    if max_volume <= 0:
        agg["citizen_volume_norm"] = 0.0
    else:
        agg["citizen_volume_norm"] = (agg["submission_count"].astype("float64") / float(max_volume)).clip(0.0, 1.0)

    # 2. urgency_norm = clamp(mean_urgency, 0.0, 1.0)
    agg["urgency_norm"] = agg["mean_urgency"].clip(0.0, 1.0)

    # 3. data_deficit_norm = min(1.0, max(0.0, deficit) / 3.0)
    agg["data_deficit_norm"] = (agg["data_deficit"].clip(lower=0.0) / 3.0).clip(0.0, 1.0)

    # 4. population_norm = min(1.0, population / max_population)
    eff_max_pop = max(max_population, int(agg["population_affected"].max()), 1)
    agg["population_norm"] = (agg["population_affected"].astype("float64") / float(eff_max_pop)).clip(0.0, 1.0)

    agg["gap_score"] = (
        w1 * agg["citizen_volume_norm"]
        + w2 * agg["urgency_norm"]
        + w3 * agg["data_deficit_norm"]
        + w4 * agg["population_norm"]
    ).clip(0.0, 1.0)

    agg = agg.sort_values(
        by=["gap_score", "theme", "ward_id"],
        ascending=[False, True, True],
    )
    if limit is not None:
        agg = agg.head(limit)

    pdf = agg.to_pandas() if hasattr(agg, "to_pandas") else agg
    return pdf.to_dict(orient="records")


def compute_gap_scores_rapids(
    weights: dict[str, float],
    use_gpu: bool = True,
    data_path: str | None = None,
    limit: int | None = 20,
) -> tuple[list[AcceleratedResult], bool]:
    """
    Compute Gap Scores over the Parquet dataset using GPU (cuDF) or CPU (pandas).
    Separates Parquet load time (`load_ms`) from computation time (`compute_ms`).

    Returns:
        (results, actually_used_gpu)
    """
    target_path = data_path or DATA_PATH
    if not os.path.exists(target_path):
        logger.warning("5M dataset not found at %s. Run generate_massive_dataset.py first.", target_path)
        return [], False

    actually_gpu = False
    df_lib: Any = pd

    if use_gpu:
        gpu_ok, info = is_cudf_gpu_available()
        if gpu_ok:
            import cudf  # type: ignore[import-not-found]

            df_lib = cudf
            actually_gpu = True
            logger.info("Using NVIDIA cuDF %s (GPU) for Gap Score computation", info)
        else:
            logger.warning("NVIDIA GPU / cuDF unavailable (%s) — falling back to pandas CPU", info)

    t0 = time.perf_counter()
    df = df_lib.read_parquet(target_path)
    t1 = time.perf_counter()
    records = compute_dataframe_gap_scores(df=df, df_lib=df_lib, weights=weights, limit=limit)
    t2 = time.perf_counter()

    load_ms = int((t1 - t0) * 1000)
    compute_ms = int((t2 - t1) * 1000)
    elapsed_ms = int((t2 - t0) * 1000)
    logger.info(
        "Gap Score computed in %dms total (load=%dms, compute=%dms, GPU=%s)",
        elapsed_ms, load_ms, compute_ms, actually_gpu,
    )

    results = [
        AcceleratedResult(
            theme=str(r["theme"]),
            ward_id=str(r["ward_id"]),
            gap_score=float(r["gap_score"]),
            citizen_volume_norm=float(r["citizen_volume_norm"]),
            urgency_norm=float(r["urgency_norm"]),
            data_deficit_norm=float(r["data_deficit_norm"]),
            population_norm=float(r["population_norm"]),
            population_affected=int(r["population_affected"]),
            submission_count=int(r["submission_count"]),
            mean_urgency=float(r["mean_urgency"]),
            elapsed_ms=elapsed_ms,
            load_ms=load_ms,
            compute_ms=compute_ms,
            accelerated=actually_gpu,
        )
        for r in records
    ]
    return results, actually_gpu
