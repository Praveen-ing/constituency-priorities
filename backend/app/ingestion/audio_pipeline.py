"""
Audio ingestion pipeline: Cloud Speech-to-Text v2 (chirp_2) → Translation API → normalized text.
Supports both GCS URIs (gs://...) and base64 data URIs (data:audio/...;base64,...).
"""
from __future__ import annotations

import base64
import logging
import re
from typing import Any

from google.cloud import speech_v2 as speech
from google.cloud import translate_v2 as translate

from app.config import get_settings

logger = logging.getLogger(__name__)

SUPPORTED_LANGUAGES = {
    "hi-IN": "Hindi",
    "te-IN": "Telugu",
    "ta-IN": "Tamil",
    "kn-IN": "Kannada",
    "mr-IN": "Marathi",
    "en-IN": "English (India)",
}
TARGET_LANGUAGE = "en"
_AUDIO_DATA_URI_RE = re.compile(
    r"^data:(?P<mime>audio/[a-zA-Z0-9.+-]+)(?:;[^,]*)?;base64,(?P<data>.+)$",
    re.DOTALL,
)


def _decode_audio_data_uri(audio_source: str) -> bytes | None:
    """Decode a base64 audio data URI into raw bytes if applicable."""
    match = _AUDIO_DATA_URI_RE.match(audio_source.strip())
    if not match:
        return None
    return base64.b64decode(match.group("data"))


def transcribe_audio(
    audio_source: str,
    language_code: str = "hi-IN",
) -> tuple[str, str, str | None]:
    """
    Transcribe audio from a GCS URI or base64 data URI using Cloud Speech-to-Text v2 (chirp_2).

    Args:
        audio_source: GCS URI (gs://bucket/file.ogg) or data:audio/...;base64,... string
        language_code: BCP-47 code of the spoken language

    Returns:
        (transcript, detected_language_code, error_reason) tuple
    """
    settings = get_settings()
    lang_codes = list(dict.fromkeys([language_code or "hi-IN", "hi-IN", "en-IN"]))

    try:
        client = speech.SpeechClient()
        config = speech.RecognitionConfig(
            auto_decoding_config=speech.AutoDetectDecodingConfig(),
            language_codes=lang_codes,
            model="chirp_2",
        )
        recognizer = f"projects/{settings.gcp_project}/locations/global/recognizers/_"

        audio_bytes = _decode_audio_data_uri(audio_source)
        if audio_bytes is not None:
            request = speech.RecognizeRequest(
                recognizer=recognizer,
                config=config,
                content=audio_bytes,
            )
        elif audio_source.startswith("gs://"):
            request = speech.RecognizeRequest(
                recognizer=recognizer,
                config=config,
                uri=audio_source,
            )
        else:
            return "", language_code, "Unsupported audio URI format (expected gs:// or data:audio/...)"

        response = client.recognize(request=request)
        transcript = " ".join(
            result.alternatives[0].transcript
            for result in response.results
            if result.alternatives
        ).strip()
        if not transcript:
            return "", language_code, "No speech recognized in audio."
        return transcript, language_code, None
    except Exception as exc:
        logger.error("STT (chirp_2) failed: %s", exc)
        return "", language_code, str(exc)


def translate_to_english(text: str, source_language: str = "hi") -> str:
    """
    Translate text to English using Cloud Translation API.
    Returns original text if already English or translation fails.
    """
    if not text or source_language.startswith("en"):
        return text

    try:
        client = translate.Client()
        result = client.translate(text, source_language=source_language, target_language="en")
        return result["translatedText"]
    except Exception as exc:
        logger.warning("Translation failed: %s", exc)
        return text


def process_audio(audio_source: str, language_hint: str = "hi-IN") -> dict[str, Any]:
    """
    Full audio pipeline: GCS URI or base64 data URI → Chirp 2 transcript → English translation.

    Returns dict with keys:
        transcript, translated_text, detected_language, ai_used, fallback_reason
    """
    transcript, detected_lang, error_reason = transcribe_audio(audio_source, language_hint)
    if not transcript:
        return {
            "transcript": "",
            "translated_text": "",
            "detected_language": detected_lang,
            "ai_used": False,
            "fallback_reason": error_reason or "Cloud Speech-to-Text v2 unavailable.",
        }

    lang_short = detected_lang.split("-")[0]
    translated = translate_to_english(transcript, lang_short)

    return {
        "transcript": transcript,
        "translated_text": translated,
        "detected_language": detected_lang,
        "ai_used": True,
        "fallback_reason": None,
    }
