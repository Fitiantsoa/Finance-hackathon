"""Thin Gemini wrapper. Every function returns None when Gemini is off or fails,
so callers always have a deterministic fallback."""
from __future__ import annotations

import json
import logging

from . import config

log = logging.getLogger(__name__)
_client = None


def available() -> bool:
    return config.USE_GEMINI and _get_client() is not None


def _get_client():
    global _client
    if _client is not None:
        return _client
    if not config.USE_GEMINI:
        return None
    try:
        from google import genai  # pip install google-genai
        _client = genai.Client(api_key=config.GEMINI_API_KEY)
    except Exception as exc:  # library missing or bad key
        log.warning("Gemini unavailable, using fallback: %s", exc)
        _client = None
    return _client


def generate_json(system: str, prompt: str, schema: dict) -> dict | None:
    """Structured output: returns a dict matching `schema`, or None."""
    client = _get_client()
    if client is None:
        return None
    try:
        from google.genai import types
        cfg = types.GenerateContentConfig(
            system_instruction=system,
            temperature=0,
            response_mime_type="application/json",
            response_json_schema=schema,
        )
        resp = client.models.generate_content(model=config.GEMINI_MODEL, contents=prompt, config=cfg)
        return json.loads(resp.text)
    except Exception as exc:
        log.warning("Gemini JSON call failed, using fallback: %s", exc)
        return None


def generate_text(system: str, prompt: str) -> str | None:
    client = _get_client()
    if client is None:
        return None
    try:
        from google.genai import types
        cfg = types.GenerateContentConfig(system_instruction=system, temperature=0.2)
        resp = client.models.generate_content(model=config.GEMINI_MODEL, contents=prompt, config=cfg)
        return (resp.text or "").strip() or None
    except Exception as exc:
        log.warning("Gemini text call failed, using fallback: %s", exc)
        return None
