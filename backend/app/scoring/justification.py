"""
Justification string generation using Gemini 2.5 Pro.

This module receives COMPUTED NUMBERS from gap_score.py — it never
receives raw citizen submissions or raw data. It only explains the score.

Rule from AGENTS.md: Never call Gemini Pro in a per-submission hot path.
This is called ONCE per ranked priority item (bounded to <= 20 calls per constituency).
"""
from __future__ import annotations

import logging

import google.generativeai as genai

from app.config import get_settings
from app.nlp.prompts import JUSTIFICATION_PROMPT

logger = logging.getLogger(__name__)


def _has_valid_gemini_key(api_key: str) -> bool:
    return bool(api_key and api_key.strip() and api_key.strip() != "your_gemini_api_key")


def generate_justification_with_meta(
    theme_name: str,
    ward_name: str,
    constituency_name: str,
    volume: int,
    days: int,
    urgency_pct: float,
    deficit_description: str,
    population: int,
    gap_score: float,
    rank: int,
    total: int,
) -> tuple[str, bool]:
    """
    Generate a plain-English justification sentence for a Gap Score result.

    Returns:
        (justification_text, used_live_gemini_pro)
    """
    settings = get_settings()

    if not _has_valid_gemini_key(settings.gemini_api_key):
        logger.debug("GEMINI_API_KEY not set — using template justification")
        level = "HIGH" if gap_score >= 0.65 else "MEDIUM" if gap_score >= 0.40 else "LOW"
        return (
            f"{volume} citizen submissions ({urgency_pct:.0f}% urgent) + {deficit_description} "
            f"in {ward_name} drives {level} priority rating for {theme_name}.",
            False,
        )

    genai.configure(api_key=settings.gemini_api_key)
    model = genai.GenerativeModel(
        model_name=settings.gemini_pro_model,
        generation_config=genai.types.GenerationConfig(
            temperature=0.2,
            max_output_tokens=80,
        ),
    )

    prompt = JUSTIFICATION_PROMPT.format(
        theme_name=theme_name,
        ward_name=ward_name,
        constituency_name=constituency_name,
        volume=volume,
        days=days,
        urgency_pct=f"{urgency_pct:.0f}",
        deficit_description=deficit_description,
        population=f"{population:,}",
        gap_score=gap_score,
        rank=rank,
        total=total,
    )

    try:
        response = model.generate_content(prompt)
        return response.text.strip(), True
    except Exception as exc:
        logger.warning("Justification generation failed: %s", exc)
        level = "HIGH" if gap_score >= 0.65 else "MEDIUM" if gap_score >= 0.40 else "LOW"
        return (
            f"{volume} citizen submissions ({urgency_pct:.0f}% urgent) + {deficit_description} "
            f"in {ward_name} drives {level} priority rating for {theme_name}.",
            False,
        )


def generate_justification(
    theme_name: str,
    ward_name: str,
    constituency_name: str,
    volume: int,
    days: int,
    urgency_pct: float,
    deficit_description: str,
    population: int,
    gap_score: float,
    rank: int,
    total: int,
) -> str:
    """Return only the justification string for backward compatibility."""
    text, _ = generate_justification_with_meta(
        theme_name=theme_name,
        ward_name=ward_name,
        constituency_name=constituency_name,
        volume=volume,
        days=days,
        urgency_pct=urgency_pct,
        deficit_description=deficit_description,
        population=population,
        gap_score=gap_score,
        rank=rank,
        total=total,
    )
    return text
