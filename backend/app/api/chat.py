"""POST /chat — MP Dashboard Q&A using Gemini 2.5 Pro over computed priority summaries."""
from __future__ import annotations

import logging
from typing import Any

import google.generativeai as genai
from fastapi import APIRouter
from pydantic import BaseModel

from app.config import get_settings
from app.nlp.prompts import DATA_CHAT_PROMPT

logger = logging.getLogger(__name__)
router = APIRouter()


class ChatRequest(BaseModel):
    message: str
    context_data: list[dict[str, Any]]


class ChatResponse(BaseModel):
    reply: str
    ai_used: bool = True
    model_used: str = "gemini-2.5-pro"


@router.post("/chat", response_model=ChatResponse)
async def chat_with_data(request: ChatRequest) -> ChatResponse:
    """Answer natural language questions about computed dashboard priority data using Gemini 2.5 Pro."""
    settings = get_settings()
    api_key = settings.gemini_api_key
    model_name = settings.gemini_pro_model

    if not api_key or api_key.strip() in ("", "your_gemini_api_key"):
        if request.context_data:
            top = request.context_data[0]
            fallback_msg = (
                f"[Fallback Mode — GEMINI_API_KEY not configured]: Based on the current computed "
                f"priorities, the top priority is '{top.get('theme')}' in '{top.get('ward')}' "
                f"(Gap Score {top.get('gap_score')}, {top.get('submissions')} submissions)."
            )
        else:
            fallback_msg = (
                "[Fallback Mode — GEMINI_API_KEY not configured]: "
                "There are currently no priorities listed in the system."
            )
        return ChatResponse(reply=fallback_msg, ai_used=False, model_used=model_name)

    try:
        genai.configure(api_key=api_key)
        model = genai.GenerativeModel(model_name)
        prompt = DATA_CHAT_PROMPT.format(
            context_data=request.context_data,
            message=request.message,
        )
        response = model.generate_content(prompt)
        return ChatResponse(reply=response.text.strip(), ai_used=True, model_used=model_name)
    except Exception as exc:
        logger.warning("Chat API error (%s): %s", model_name, exc)
        if request.context_data:
            top = request.context_data[0]
            err_msg = (
                f"[Fallback Mode — Gemini API error]: Unable to query {model_name}. "
                f"Current #1 ranked priority in snapshot is '{top.get('theme')}' in "
                f"'{top.get('ward')}' (Gap Score {top.get('gap_score')})."
            )
        else:
            err_msg = f"[Fallback Mode — Gemini API error]: Unable to query {model_name}."
        return ChatResponse(reply=err_msg, ai_used=False, model_used=model_name)
