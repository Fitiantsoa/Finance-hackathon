"""Gemma via Ollama's OpenAI-compatible endpoint (same approach as desk/agents/llm.py).

chat() / chat_json() raise on failure. generate_text() / generate_json() are the safe
variants the agents use: they return None when the LLM is off or fails, so callers
always have a deterministic fallback."""
from __future__ import annotations

import json
import logging
import re
from typing import TypeVar

from pydantic import BaseModel, ValidationError

from . import config

log = logging.getLogger(__name__)
T = TypeVar("T", bound=BaseModel)
_client = None


def get_client():
    """OpenAI client pointed at Ollama. Ollama ignores the key, but the client requires one."""
    global _client
    if _client is None:
        from openai import OpenAI
        _client = OpenAI(base_url=config.OLLAMA_BASE_URL, api_key="ollama",
                         timeout=config.LLM_TIMEOUT, max_retries=0)
    return _client


def available() -> bool:
    if not config.USE_LLM:
        return False
    try:
        get_client()
        return True
    except Exception:
        return False


def chat(prompt: str, system: str | None = None, temperature: float = 0,
         json_mode: bool = False, model: str | None = None) -> str:
    messages = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})
    kwargs = {"response_format": {"type": "json_object"}} if json_mode else {}
    resp = get_client().chat.completions.create(
        model=model or config.GEMMA_MODEL,
        messages=messages,
        temperature=temperature,
        max_tokens=512,
        # Gemma 4 "thinks" by default over /v1: ~10x slower and not needed for these short tasks.
        reasoning_effort="none",
        **kwargs,
    )
    choice = resp.choices[0]
    if choice.finish_reason == "length":
        raise ValueError("LLM reply truncated (max_tokens reached)")
    return (choice.message.content or "").strip()


def _extract_json(text: str) -> str:
    """Strip ```json fences or surrounding prose the model may add."""
    fenced = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if fenced:
        text = fenced.group(1)
    start, end = text.find("{"), text.rfind("}")
    return text[start:end + 1] if start != -1 and end > start else text


def chat_json(prompt: str, schema: type[T], system: str | None = None, retries: int = 2,
              model: str | None = None) -> T:
    """Ask for JSON only, validate with Pydantic, retry with the validation error."""
    # json_object mode, not json_schema: schema-constrained decoding on Ollama's MLX runner
    # can loop on whitespace. The schema goes in the prompt and Pydantic enforces it.
    sys_msg = ((system + "\n\n") if system else "") + (
        "Reply with ONE JSON object only, no prose, no code fences. "
        f"It must match this JSON schema:\n{json.dumps(schema.model_json_schema())}"
    )
    current = prompt
    last_error: Exception | None = None
    for _ in range(retries + 1):
        raw = chat(current, system=sys_msg, json_mode=True, model=model)
        try:
            return schema.model_validate_json(_extract_json(raw))
        except ValidationError as exc:
            last_error = exc
            current = (f"{prompt}\n\nYour previous answer was invalid:\n{raw}\n\n"
                       f"Validation error:\n{exc}\n\nReturn corrected JSON only.")
    raise ValueError(f"chat_json failed after {retries + 1} attempts: {last_error}")


# --- Safe variants used by the agents (None = use the deterministic fallback) ------------

def generate_json(system: str, prompt: str, schema: type[T]) -> dict | None:
    if not config.USE_LLM:
        return None
    try:
        return chat_json(prompt, schema, system=system).model_dump()
    except Exception as exc:
        log.warning("LLM JSON call failed, using fallback: %s", exc)
        return None


def generate_text(system: str, prompt: str) -> str | None:
    if not config.USE_LLM:
        return None
    try:
        return chat(prompt, system=system, temperature=0.2) or None
    except Exception as exc:
        log.warning("LLM text call failed, using fallback: %s", exc)
        return None
