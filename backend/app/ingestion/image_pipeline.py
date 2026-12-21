"""
Image ingestion pipeline: Gemini 2.5 Flash multimodal → caption + classification.
Supports both GCS URIs (gs://...) and base64 data URIs (data:image/...;base64,...).
"""
from __future__ import annotations

import base64
import json
import logging
import re

import google.generativeai as genai
from google.cloud import storage

from app.config import get_settings
from app.nlp.prompts import IMAGE_CLASSIFY_PROMPT

logger = logging.getLogger(__name__)

VALID_THEMES = {
    "education", "water", "roads", "health",
    "sanitation", "electricity", "housing", "employment", "other",
}
_DATA_URI_RE = re.compile(r"^data:(?P<mime>image/[a-zA-Z0-9.+-]+);base64,(?P<data>.+)$", re.DOTALL)


def _has_valid_gemini_key(api_key: str) -> bool:
    return bool(api_key and api_key.strip() and api_key.strip() != "your_gemini_api_key")


def download_from_gcs(gcs_uri: str) -> bytes:
    """Download file bytes from GCS URI."""
    path = gcs_uri.replace("gs://", "")
    bucket_name, *parts = path.split("/")
    blob_name = "/".join(parts)

    client = storage.Client()
    bucket = client.bucket(bucket_name)
    blob = bucket.blob(blob_name)
    return blob.download_as_bytes()


def _load_image_bytes(image_source: str) -> tuple[bytes, str]:
    """Load image bytes and mime type from a data URI or GCS URI."""
    match = _DATA_URI_RE.match(image_source.strip())
    if match:
        mime_type = match.group("mime")
        image_bytes = base64.b64decode(match.group("data"))
        return image_bytes, mime_type

    if image_source.startswith("gs://"):
        image_bytes = download_from_gcs(image_source)
        lower = image_source.lower()
        mime_type = "image/png" if lower.endswith(".png") else "image/jpeg"
        return image_bytes, mime_type

    # Preserve backward compatibility if callers mock download_from_gcs directly
    image_bytes = download_from_gcs(image_source)
    return image_bytes, "image/jpeg"


def process_image(image_source: str) -> dict:
    """
    Full image pipeline: GCS URI or base64 data URI → Gemini 2.5 Flash multimodal analysis.

    Returns dict with keys:
        description, theme, urgency, facility_type, issue_summary, translated_text,
        ai_used, fallback_reason
    """
    settings = get_settings()
    if not _has_valid_gemini_key(settings.gemini_api_key):
        logger.warning("GEMINI_API_KEY not configured — returning manual-review image fallback")
        return {
            "description": "AI image analysis unavailable (GEMINI_API_KEY not configured).",
            "theme": "other",
            "urgency": 0.3,
            "facility_type": None,
            "issue_summary": "Photo submitted without AI analysis — manual review needed.",
            "translated_text": "Citizen submitted a photo (manual review needed).",
            "ai_used": False,
            "fallback_reason": "GEMINI_API_KEY is not configured.",
        }

    genai.configure(api_key=settings.gemini_api_key)
    model = genai.GenerativeModel(
        model_name=settings.gemini_flash_model,
        generation_config=genai.types.GenerationConfig(
            temperature=0.0,
            response_mime_type="application/json",
        ),
    )

    try:
        image_bytes, mime_type = _load_image_bytes(image_source)
        image_part = {"mime_type": mime_type, "data": image_bytes}

        response = model.generate_content([IMAGE_CLASSIFY_PROMPT, image_part])
        data = json.loads(response.text.strip())

        theme = str(data.get("theme", "other")).lower().strip()
        if theme not in VALID_THEMES:
            theme = "other"

        urgency = max(0.0, min(1.0, float(data.get("urgency", 0.3))))
        description = data.get("description", "")
        issue_summary = data.get("issue_summary", description)

        return {
            "description": description,
            "theme": theme,
            "urgency": urgency,
            "facility_type": data.get("facility_type"),
            "issue_summary": issue_summary,
            "translated_text": issue_summary or description,
            "ai_used": True,
            "fallback_reason": None,
        }
    except Exception as exc:
        logger.error("Image pipeline failed: %s", exc)
        return {
            "description": "Unable to analyze image.",
            "theme": "other",
            "urgency": 0.3,
            "facility_type": None,
            "issue_summary": "Citizen submitted a photo — manual review needed.",
            "translated_text": "Citizen submitted a photo.",
            "ai_used": False,
            "fallback_reason": str(exc),
        }
