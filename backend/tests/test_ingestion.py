"""Tests for multimodal text, image (Gemini Flash), and audio (Chirp 2) ingestion."""
import base64
from unittest.mock import MagicMock, patch

from app.ingestion.audio_pipeline import process_audio
from app.ingestion.image_pipeline import process_image
from app.ingestion.text_pipeline import process_text


def test_process_text():
    assert process_text("  hello   world  ") == "hello world"
    assert process_text("Please fix the road here https://maps.google.com/?q=123") == "Please fix the road here"
    assert process_text("See http://example.com for details") == "See for details"
    assert process_text("") == ""
    assert process_text(None) == ""


@patch("app.ingestion.image_pipeline.download_from_gcs")
@patch("app.ingestion.image_pipeline.genai.GenerativeModel")
@patch("app.ingestion.image_pipeline.get_settings")
def test_process_image_success(mock_settings, mock_genai_model, mock_download):
    mock_settings.return_value = MagicMock(
        gemini_api_key="test-key-123",
        gemini_flash_model="gemini-2.5-flash",
    )
    mock_download.return_value = b"fake_image_bytes"

    mock_response = MagicMock()
    mock_response.text = (
        '{"description": "A pothole", "theme": "roads", "urgency": 0.8, '
        '"facility_type": "road", "issue_summary": "Pothole on main street"}'
    )
    mock_instance = MagicMock()
    mock_instance.generate_content.return_value = mock_response
    mock_genai_model.return_value = mock_instance

    result = process_image("gs://bucket/test.jpg")

    assert result["theme"] == "roads"
    assert result["urgency"] == 0.8
    assert result["description"] == "A pothole"
    assert result["ai_used"] is True


@patch("app.ingestion.image_pipeline.genai.GenerativeModel")
@patch("app.ingestion.image_pipeline.get_settings")
def test_process_image_base64_data_uri_success(mock_settings, mock_genai_model):
    mock_settings.return_value = MagicMock(
        gemini_api_key="test-key-123",
        gemini_flash_model="gemini-2.5-flash",
    )
    mock_response = MagicMock()
    mock_response.text = (
        '{"description": "Overflowing drain", "theme": "sanitation", "urgency": 0.85, '
        '"facility_type": "drain", "issue_summary": "Blocked storm drain"}'
    )
    mock_instance = MagicMock()
    mock_instance.generate_content.return_value = mock_response
    mock_genai_model.return_value = mock_instance

    b64 = base64.b64encode(b"\x89PNG\r\n\x1a\nfakepng").decode("ascii")
    result = process_image(f"data:image/png;base64,{b64}")

    assert result["ai_used"] is True
    assert result["theme"] == "sanitation"
    assert result["urgency"] == 0.85
    call_args = mock_instance.generate_content.call_args[0][0]
    assert call_args[1]["mime_type"] == "image/png"


@patch("app.ingestion.image_pipeline.get_settings")
def test_process_image_no_api_key_fallback(mock_settings):
    mock_settings.return_value = MagicMock(gemini_api_key="", gemini_flash_model="gemini-2.5-flash")
    result = process_image("data:image/jpeg;base64,/9j/4AAQ")
    assert result["ai_used"] is False
    assert result["theme"] == "other"
    assert "GEMINI_API_KEY" in result["fallback_reason"]


@patch("app.ingestion.image_pipeline.download_from_gcs")
@patch("app.ingestion.image_pipeline.get_settings")
def test_process_image_failure(mock_settings, mock_download):
    mock_settings.return_value = MagicMock(
        gemini_api_key="test-key-123",
        gemini_flash_model="gemini-2.5-flash",
    )
    mock_download.side_effect = Exception("Failed to download")

    result = process_image("gs://bucket/test.jpg")

    assert result["theme"] == "other"
    assert result["urgency"] == 0.3
    assert result["description"] == "Unable to analyze image."
    assert result["ai_used"] is False


@patch("app.ingestion.audio_pipeline.translate.Client")
@patch("app.ingestion.audio_pipeline.speech.SpeechClient")
@patch("app.ingestion.audio_pipeline.get_settings")
def test_process_audio_base64_chirp2_and_translate(mock_settings, mock_speech_cls, mock_trans_cls):
    mock_settings.return_value = MagicMock(gcp_project="demo-proj")

    alt = MagicMock()
    alt.transcript = "हमारे वार्ड में पानी नहीं आ रहा है"
    res_item = MagicMock()
    res_item.alternatives = [alt]
    mock_speech_cls.return_value.recognize.return_value = MagicMock(results=[res_item])
    mock_trans_cls.return_value.translate.return_value = {
        "translatedText": "There is no water supply in our ward"
    }

    b64_audio = base64.b64encode(b"fake_webm_audio").decode("ascii")
    result = process_audio(f"data:audio/webm;codecs=opus;base64,{b64_audio}", "hi-IN")

    assert result["ai_used"] is True
    assert result["detected_language"] == "hi-IN"
    assert result["transcript"] == "हमारे वार्ड में पानी नहीं आ रहा है"
    assert result["translated_text"] == "There is no water supply in our ward"
    req_passed = mock_speech_cls.return_value.recognize.call_args.kwargs["request"]
    assert req_passed.config.model == "chirp_2"
    assert req_passed.content == b"fake_webm_audio"


@patch("app.ingestion.audio_pipeline.speech.SpeechClient")
def test_process_audio_unavailable_fallback(mock_speech_cls):
    mock_speech_cls.side_effect = Exception("Missing GCP credentials")
    b64_audio = base64.b64encode(b"fake_webm_audio").decode("ascii")
    result = process_audio(f"data:audio/webm;base64,{b64_audio}", "te-IN")

    assert result["ai_used"] is False
    assert result["transcript"] == ""
    assert result["translated_text"] == ""
    assert "Missing GCP credentials" in result["fallback_reason"]
