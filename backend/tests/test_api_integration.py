"""API integration tests using FastAPI TestClient with an isolated SQLite DB."""
import base64
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.db import bigquery_client
from main import app


@pytest.fixture()
def isolated_client(tmp_path, monkeypatch):
    db_file = tmp_path / "test_integration.sqlite3"
    monkeypatch.setattr(bigquery_client, "_DB_PATH", str(db_file))
    bigquery_client._ensure_sqlite_schema()

    hs_file = Path(__file__).resolve().parents[1] / "data" / "health_score.json"
    orig_hs = hs_file.read_text(encoding="utf-8") if hs_file.exists() else None
    yield TestClient(app)
    if orig_hs is not None:
        hs_file.write_text(orig_hs, encoding="utf-8")


def test_health_endpoint(isolated_client):
    resp = isolated_client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"


def test_recompute_ward_level_and_bounded_pro_calls(isolated_client):
    # Insert submissions across distinct (theme, ward_id) pairs
    rows = [
        {
            "id": "sub_edu_raj_1",
            "media_type": "text",
            "content": "School overcrowded",
            "theme": "education",
            "ward_id": "rajapuram",
            "urgency_score": 0.9,
        },
        {
            "id": "sub_edu_old_1",
            "media_type": "text",
            "content": "Old city school lacks desks",
            "theme": "education",
            "ward_id": "old_city",
            "urgency_score": 0.6,
        },
        {
            "id": "sub_wat_riv_1",
            "media_type": "text",
            "content": "Low water pressure",
            "theme": "water",
            "ward_id": "riverside",
            "urgency_score": 0.85,
        },
    ]
    for r in rows:
        bigquery_client.insert_submission(r)

    resp1 = isolated_client.post("/priorities/recompute?dataset=live&sync=true")
    assert resp1.status_code == 202
    data1 = resp1.json()
    assert data1["priorities_updated"] == 3
    assert data1["pro_calls_attempted"] <= 21
    assert data1["actually_used_gpu"] is False

    # Recompute again and verify no duplicate rows are created in SQLite
    resp2 = isolated_client.post("/priorities/recompute?dataset=live&sync=true")
    assert resp2.status_code == 202

    pri_resp = isolated_client.get("/priorities?limit=50")
    assert pri_resp.status_code == 200
    priorities = pri_resp.json()["priorities"]
    assert len(priorities) == 3

    # Verify old_city education deficit > rajapuram education deficit (800/600 vs 650/700)
    by_pair = {(p["theme_id"], p["ward_id"]): p for p in priorities}
    assert by_pair[("education", "old_city")]["breakdown"]["data_deficit_norm"] > 0.0
    assert by_pair[("education", "rajapuram")]["breakdown"]["data_deficit_norm"] == 0.0
    # Verify distinct ward populations (85,000 vs 45,000)
    assert (
        by_pair[("education", "old_city")]["breakdown"]["population_norm"]
        > by_pair[("education", "rajapuram")]["breakdown"]["population_norm"]
    )


def test_analyze_image_and_chat_fallback_without_keys(isolated_client):
    b64 = base64.b64encode(b"\x89PNG\r\n\x1a\nfakepng").decode("ascii")
    img_resp = isolated_client.post(
        "/submissions/analyze-image",
        json={"content": f"data:image/png;base64,{b64}", "original_language": "en-IN"},
    )
    assert img_resp.status_code == 200
    img_body = img_resp.json()
    assert img_body["ai_used"] is False
    assert "GEMINI_API_KEY" in img_body["fallback_reason"]

    chat_resp = isolated_client.post(
        "/chat",
        json={
            "message": "Top priority?",
            "context_data": [{"theme": "Water Supply", "ward": "Old City", "gap_score": 0.74, "submissions": 31}],
        },
    )
    assert chat_resp.status_code == 200
    chat_body = chat_resp.json()
    assert chat_body["ai_used"] is False
    assert chat_body["model_used"] == "gemini-2.5-pro"
    assert "Fallback Mode" in chat_body["reply"]


@patch("app.api.chat.genai.GenerativeModel")
@patch("app.api.chat.get_settings")
def test_chat_uses_gemini_2_5_pro_with_key(mock_settings, mock_genai_model, isolated_client):
    mock_settings.return_value = MagicMock(
        gemini_api_key="test-key-123",
        gemini_pro_model="gemini-2.5-pro",
    )
    mock_instance = MagicMock()
    mock_instance.generate_content.return_value = MagicMock(text="Old City Water Supply is #1.")
    mock_genai_model.return_value = mock_instance

    chat_resp = isolated_client.post(
        "/chat",
        json={
            "message": "Which ward is top priority?",
            "context_data": [{"theme": "Water Supply", "ward": "Old City", "gap_score": 0.74, "submissions": 31}],
        },
    )
    assert chat_resp.status_code == 200
    body = chat_resp.json()
    assert body["ai_used"] is True
    assert body["model_used"] == "gemini-2.5-pro"
    mock_genai_model.assert_called_once_with("gemini-2.5-pro")
