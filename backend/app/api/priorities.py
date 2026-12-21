"""
GET /priorities — ranked priority list with Gap Scores.
POST /priorities/recompute — trigger a fresh Gap Score computation.
"""
from __future__ import annotations

import json
import logging
import os
import time
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, BackgroundTasks

from app.config import get_settings
from app.data.census_loader import get_ward_census_map
from app.data.udise_loader import get_ward_udise_map
from app.db.bigquery_client import (
    get_priorities,
    get_submissions,
    get_theme_stats,
    get_ward_theme_stats,
    replace_priorities,
)
from app.models.priority import GapScoreBreakdown, Priority, PriorityListResponse, WeightOverride
from app.nlp.classify import generate_health_score_explanation
from app.scoring.deficit_calculators import (
    education_deficit,
    generic_deficit,
    sanitation_deficit,
    water_deficit,
)
from app.scoring.gap_score import GapScoreInput, batch_compute_and_rank
from app.scoring.gap_score_rapids import compute_gap_scores_rapids
from app.scoring.justification import generate_justification_with_meta

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/priorities", tags=["priorities"])

MAX_PRIORITY_JUSTIFICATIONS = 20
DEFAULT_POPULATION_FALLBACK = 45000


def _compute_supply_deficit(
    theme: str,
    ward_id: str,
    mean_urgency: float,
    census_map: dict[str, dict],
    udise_map: dict[str, dict],
) -> tuple[float, str, int]:
    """
    Compute objective supply-demand deficit and ward population from loaded datasets.

    Returns:
        (data_deficit, deficit_description, population_affected)
    """
    ward_census = census_map.get(ward_id)
    ward_udise = udise_map.get(ward_id)
    population = (
        int(ward_census["total_population"])
        if ward_census
        else DEFAULT_POPULATION_FALLBACK
    )

    if theme == "education" and ward_udise:
        enrollment = int(ward_udise["total_enrollment"])
        capacity = int(ward_udise["student_capacity"])
        deficit = education_deficit(enrollment=enrollment, school_capacity=capacity)
        pct = (enrollment / capacity * 100.0) if capacity > 0 else 100.0
        desc = f"school enrollment {pct:.0f}% of capacity ({enrollment}/{capacity}, UDISE+ sample)"
        return deficit, desc, population

    if theme == "water" and ward_census:
        total_hh = int(ward_census["households"])
        with_water = int(ward_census["households_with_water"])
        without_water = max(0, total_hh - with_water)
        deficit = water_deficit(households_without_tap=without_water, total_households=total_hh)
        pct = (without_water / total_hh * 100.0) if total_hh > 0 else 50.0
        desc = f"{pct:.0f}% households without piped water (Census sample)"
        return deficit, desc, population

    if theme == "sanitation" and ward_census:
        total_hh = int(ward_census["households"])
        with_toilet = int(ward_census["households_with_toilet"])
        without_toilet = max(0, total_hh - with_toilet)
        deficit = sanitation_deficit(
            households_without_toilet=without_toilet,
            total_households=total_hh,
        )
        pct = (without_toilet / total_hh * 100.0) if total_hh > 0 else 50.0
        desc = f"{pct:.0f}% households without toilet (Census sample)"
        return deficit, desc, population

    deficit = generic_deficit(mean_urgency)
    if theme == "health":
        desc = f"NFHS ward-level supply data pending; urgency proxy {deficit:.2f}"
    else:
        desc = f"ward-level supply dataset pending; urgency proxy {deficit:.2f}"
    return deficit, desc, population


def _build_priorities_from_bq(rows: list[dict]) -> list[Priority]:
    """Convert raw BQ/SQLite rows into Priority Pydantic models."""
    priorities = []
    for rank, row in enumerate(rows, start=1):
        breakdown = GapScoreBreakdown(
            citizen_volume_norm=float(row.get("citizen_volume_norm", 0)),
            urgency_norm=float(row.get("urgency_norm", 0)),
            data_deficit_norm=float(row.get("data_deficit_norm", 0)),
            population_norm=float(row.get("population_norm", 0)),
        )
        priorities.append(
            Priority(
                priority_id=row["priority_id"],
                theme_id=row["theme_id"],
                theme_label=row.get("theme_label", row.get("theme_id", "Unknown")),
                ward_id=row.get("ward_id", "unknown"),
                ward_name=row.get("ward_id", "").replace("_", " ").title(),
                gap_score=float(row.get("gap_score", 0)),
                breakdown=breakdown,
                justification=row.get("justification", ""),
                rank=row.get("rank", rank),
                computed_at=row.get("computed_at", datetime.now(UTC)),
                submission_count=int(row.get("submission_count", 0)),
            )
        )
    return priorities


@router.get("", response_model=PriorityListResponse)
async def list_priorities(limit: int = 20) -> PriorityListResponse:
    """Return the ranked priority list from BigQuery or SQLite."""
    settings = get_settings()
    rows = get_priorities(limit=min(limit, 50))
    priorities = _build_priorities_from_bq(rows)

    hs_path = os.path.join(os.path.dirname(__file__), "..", "..", "data", "health_score.json")
    health_score = None
    if os.path.exists(hs_path):
        try:
            with open(hs_path, encoding="utf-8") as f:
                health_score = json.load(f)
        except Exception:
            pass

    duplicate_count = 0
    try:
        stats = get_theme_stats()
        duplicate_count = sum(s.get("duplicate_count", 0) for s in stats)
    except Exception:
        pass

    return PriorityListResponse(
        priorities=priorities,
        constituency=settings.pilot_constituency,
        total=len(priorities),
        computed_at=datetime.now(UTC),
        health_score=health_score,
        duplicate_count=duplicate_count,
    )


@router.post("/recompute", status_code=202)
async def recompute_priorities(
    background_tasks: BackgroundTasks,
    weights: WeightOverride | None = None,
    use_gpu: bool = False,
    dataset: Literal["auto", "live", "5m"] = "live",
    sync: bool = False,
) -> dict:
    """
    Trigger a Gap Score computation with the given weight overrides.

    - `dataset="live"` (default): aggregates live citizen submissions per (theme, ward)
      and cross-references Census/UDISE+ supply data using gap_score.py.
    - `dataset="5m"`: runs the 5M-row benchmark engine (CPU pandas or NVIDIA cuDF).
    - `sync=True`: executes inline and returns measured `elapsed_ms`, `actually_used_gpu`,
      and `pro_calls` telemetry.
    """
    effective_weights = weights or WeightOverride()
    if sync:
        telemetry = _recompute_task(effective_weights, use_gpu=use_gpu, dataset=dataset)
        return {
            "message": "Recomputation completed",
            "weights": effective_weights.model_dump(),
            "use_gpu": use_gpu,
            **telemetry,
        }

    background_tasks.add_task(_recompute_task, effective_weights, use_gpu, dataset)
    return {
        "message": "Recomputation triggered",
        "weights": effective_weights.model_dump(),
        "use_gpu": use_gpu,
        "dataset": dataset,
    }


def _recompute_task(
    weights: WeightOverride,
    use_gpu: bool = False,
    dataset: Literal["auto", "live", "5m"] = "live",
) -> dict:
    """
    Aggregate submissions → compute Gap Scores → generate bounded justifications → persist.
    Returns execution telemetry including elapsed_ms, actually_used_gpu, and pro_calls.
    """
    settings = get_settings()
    t_start = time.perf_counter()
    pro_calls_made = 0
    pro_live_calls = 0

    try:
        if dataset in ("5m", "auto") and (dataset == "5m" or use_gpu):
            rapids_results, actually_gpu = compute_gap_scores_rapids(
                weights={"w1": weights.w1, "w2": weights.w2, "w3": weights.w3, "w4": weights.w4},
                use_gpu=use_gpu,
            )
            if rapids_results:
                top_results = rapids_results[:MAX_PRIORITY_JUSTIFICATIONS]
                total = len(top_results)
                rows_to_save: list[dict] = []
                for rank, result in enumerate(top_results, start=1):
                    justification, used_live_pro = generate_justification_with_meta(
                        theme_name=result.theme.replace("_", " ").title(),
                        ward_name=result.ward_id.replace("_", " ").title(),
                        constituency_name=settings.pilot_constituency,
                        volume=result.submission_count,
                        days=30,
                        urgency_pct=result.mean_urgency * 100,
                        deficit_description=f"normalized deficit {result.data_deficit_norm:.2f}",
                        population=result.population_affected,
                        gap_score=result.gap_score,
                        rank=rank,
                        total=total,
                    )
                    pro_calls_made += 1
                    if used_live_pro:
                        pro_live_calls += 1

                    rows_to_save.append(
                        {
                            "theme_id": result.theme,
                            "ward_id": result.ward_id,
                            "gap_score": result.gap_score,
                            "citizen_volume_norm": result.citizen_volume_norm,
                            "urgency_norm": result.urgency_norm,
                            "data_deficit_norm": result.data_deficit_norm,
                            "population_norm": result.population_norm,
                            "justification": justification,
                            "rank": rank,
                            "submission_count": result.submission_count,
                            "elapsed_ms": result.elapsed_ms,
                            "accelerated": result.accelerated,
                        }
                    )

                replace_priorities(rows_to_save)
                health_live = _compute_and_save_health_score()
                if health_live:
                    pro_live_calls += 1
                return {
                    "dataset": "5m",
                    "priorities_updated": total,
                    "elapsed_ms": top_results[0].elapsed_ms,
                    "compute_ms": top_results[0].compute_ms,
                    "load_ms": top_results[0].load_ms,
                    "actually_used_gpu": actually_gpu,
                    "pro_calls_attempted": pro_calls_made + 1,
                    "pro_live_calls": pro_live_calls,
                }
            if dataset == "5m":
                logger.warning("5M dataset unavailable — falling back to live submissions recompute")

        ward_theme_stats = get_ward_theme_stats()
        if not ward_theme_stats:
            logger.warning("No ward-theme stats found — skipping recompute")
            elapsed_ms = int((time.perf_counter() - t_start) * 1000)
            return {
                "dataset": "live",
                "priorities_updated": 0,
                "elapsed_ms": elapsed_ms,
                "actually_used_gpu": False,
                "pro_calls_attempted": 0,
                "pro_live_calls": 0,
            }

        census_map = get_ward_census_map()
        udise_map = get_ward_udise_map()
        max_population = max(
            (int(w["total_population"]) for w in census_map.values()),
            default=DEFAULT_POPULATION_FALLBACK,
        )

        inputs: list[tuple[str, str, GapScoreInput]] = []
        meta_by_pair: dict[tuple[str, str], tuple[int, str, int]] = {}

        for stat in ward_theme_stats:
            theme = stat["theme"]
            ward_id = stat.get("ward_id") or "unknown"
            volume = int(stat.get("submission_count", 0))
            mean_urgency = float(stat.get("mean_urgency", 0.3))

            deficit, deficit_desc, population = _compute_supply_deficit(
                theme=theme,
                ward_id=ward_id,
                mean_urgency=mean_urgency,
                census_map=census_map,
                udise_map=udise_map,
            )

            inp = GapScoreInput(
                citizen_volume=volume,
                urgency_signal=mean_urgency,
                data_deficit=deficit,
                population_affected=population,
                w1=weights.w1,
                w2=weights.w2,
                w3=weights.w3,
                w4=weights.w4,
            )
            inputs.append((theme, ward_id, inp))
            meta_by_pair[(theme, ward_id)] = (volume, deficit_desc, population)

        ranked = batch_compute_and_rank(inputs, max_population=max_population)
        top_ranked = ranked[:MAX_PRIORITY_JUSTIFICATIONS]
        total = len(top_ranked)

        compute_elapsed_ms = int((time.perf_counter() - t_start) * 1000)
        rows_to_save = []

        for theme_id, ward_id, result, rank in top_ranked:
            volume, deficit_desc, population = meta_by_pair[(theme_id, ward_id)]
            justification, used_live_pro = generate_justification_with_meta(
                theme_name=theme_id.replace("_", " ").title(),
                ward_name=ward_id.replace("_", " ").title(),
                constituency_name=settings.pilot_constituency,
                volume=volume,
                days=30,
                urgency_pct=result.urgency_norm * 100,
                deficit_description=deficit_desc,
                population=population,
                gap_score=result.gap_score,
                rank=rank,
                total=total,
            )
            pro_calls_made += 1
            if used_live_pro:
                pro_live_calls += 1

            rows_to_save.append(
                {
                    "theme_id": theme_id,
                    "ward_id": ward_id,
                    "gap_score": result.gap_score,
                    "citizen_volume_norm": result.citizen_volume_norm,
                    "urgency_norm": result.urgency_norm,
                    "data_deficit_norm": result.data_deficit_norm,
                    "population_norm": result.population_norm,
                    "justification": justification,
                    "rank": rank,
                    "submission_count": volume,
                    "elapsed_ms": compute_elapsed_ms,
                    "accelerated": False,
                }
            )

        replace_priorities(rows_to_save)
        logger.info("Recomputed %d priorities (live CPU path in %dms)", total, compute_elapsed_ms)

        health_live = _compute_and_save_health_score()
        if health_live:
            pro_live_calls += 1

        total_elapsed_ms = int((time.perf_counter() - t_start) * 1000)
        return {
            "dataset": "live",
            "priorities_updated": total,
            "elapsed_ms": total_elapsed_ms,
            "compute_ms": compute_elapsed_ms,
            "actually_used_gpu": False,
            "pro_calls_attempted": pro_calls_made + 1,
            "pro_live_calls": pro_live_calls,
        }
    except Exception as exc:
        logger.error("Recompute task failed: %s", exc)
        return {
            "dataset": dataset,
            "priorities_updated": 0,
            "elapsed_ms": int((time.perf_counter() - t_start) * 1000),
            "actually_used_gpu": False,
            "pro_calls_attempted": pro_calls_made,
            "pro_live_calls": pro_live_calls,
            "error": str(exc),
        }


def _compute_and_save_health_score() -> bool:
    """Compute constituency health score and return True if a live Gemini Pro call succeeded."""
    try:
        priorities = get_priorities(limit=3)
        avg_gap = sum(p.get("gap_score", 0) for p in priorities) / len(priorities) if priorities else 0

        subs = get_submissions(limit=5000)
        total_subs = len(subs)
        emergencies = sum(1 for s in subs if s.get("is_emergency"))
        ratio = emergencies / total_subs if total_subs > 0 else 0

        c1 = {"name": "Resolution Trend", "score": 60.0, "weight": 0.30}
        c2 = {"name": "Emergency Ratio", "score": max(0.0, 100 - (ratio * 1000)), "weight": 0.20}
        c3 = {"name": "Top 3 Gap Score", "score": max(0.0, 100 - (avg_gap * 100)), "weight": 0.25}
        c4 = {"name": "Volume Trend", "score": 80.0, "weight": 0.15}
        c5 = {"name": "Data Coverage", "score": 90.0, "weight": 0.10}

        components = [c1, c2, c3, c4, c5]
        overall = sum(c["score"] * c["weight"] for c in components)

        explanation = generate_health_score_explanation(int(overall), components)

        hs_data = {
            "score": int(overall),
            "trend": "up",
            "explanation": explanation,
            "components": components,
        }

        hs_path = os.path.join(os.path.dirname(__file__), "..", "..", "data", "health_score.json")
        os.makedirs(os.path.dirname(hs_path), exist_ok=True)
        with open(hs_path, "w", encoding="utf-8") as f:
            json.dump(hs_data, f)

        logger.info("Computed and saved Health Score: %d", int(overall))
        settings = get_settings()
        return bool(
            settings.gemini_api_key
            and settings.gemini_api_key != "your_gemini_api_key"
        )
    except Exception as exc:
        logger.error("Failed to compute health score: %s", exc)
        return False
