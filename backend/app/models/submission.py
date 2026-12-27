"""
Pydantic models for citizen submissions.
"""
from __future__ import annotations

from datetime import datetime
from enum import Enum

from pydantic import BaseModel, Field


class MediaType(str, Enum):
    text = "text"
    audio = "audio"
    image = "image"


class SubmissionCreate(BaseModel):
    """Payload accepted by POST /submissions."""
    media_type: MediaType
    content: str = Field(..., description="Raw text, GCS URI for audio, or GCS URI for image")
    original_language: str = Field("unknown", description="BCP-47 language code if known")
    ward_hint: str | None = Field(None, description="Ward or locality name if user provided")
    lat: float | None = None
    lng: float | None = None
    source: str = Field("web", description="web | whatsapp | sms")
    quality_score: float | None = Field(None, description="0.0 to 100.0 quality score")
    quality_suggestions: list[str] | None = Field(None, description="List of improvement suggestions")
    user_id: str | None = None

class QualityCheckRequest(BaseModel):
    media_type: MediaType
    content: str
    original_language: str = "en"


class QualityCheckResponse(BaseModel):
    score: float
    suggestions: list[str]
    ai_used: bool = True
    fallback_message: str | None = None


class ImageAnalysisRequest(BaseModel):
    content: str = Field(..., description="Base64 data URI or GCS URI of image")
    original_language: str = "en-IN"


class ImageAnalysisResponse(BaseModel):
    description: str
    theme: str
    urgency: float
    facility_type: str | None = None
    issue_summary: str
    ai_used: bool = True
    fallback_reason: str | None = None


class Submission(BaseModel):
    """Full submission record as stored in BigQuery."""
    id: str
    created_at: datetime
    media_type: MediaType
    original_content: str
    original_language: str
    translated_text: str
    theme: str | None = None
    urgency: float = 0.0
    facility_type: str | None = None
    ward_id: str | None = None
    lat: float | None = None
    lng: float | None = None
    cluster_id: int | None = None
    source: str = "web"
    is_emergency: bool = False
    emergency_type: str | None = None
    user_id: str | None = None
    is_duplicate: bool = False
    duplicate_of: str | None = None

    class Config:
        from_attributes = True


class SubmissionResponse(BaseModel):
    """Response returned after creating a submission."""
    id: str
    message: str = "Submission received and queued for processing"
    theme: str | None = None
    urgency: float | None = None
    is_emergency: bool = False
    emergency_type: str | None = None
    user_id: str | None = None
    ai_used: bool = True
    fallback_message: str | None = None
