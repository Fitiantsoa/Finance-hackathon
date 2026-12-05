"""Gemma via Ollama's OpenAI-compatible endpoint. Owner: Person A."""
from __future__ import annotations

import json
import re
from functools import lru_cache
from typing import TypeVar

from openai import OpenAI
from pydantic import BaseModel, ValidationError

from shared.config import settings

T = TypeVar("T", bound=BaseModel)


@lru_cache(maxsize=1)
def get_client() -> OpenAI:
    # Ollama ignores the key, but the client requires one.
    return OpenAI(base_url=settings.ollama_base_url, api_key="ollama")


def _model(model: str | None) -> str:
    name = model or settings.gemma_model
    if not name:
        raise RuntimeError("GEMMA_MODEL is not set in .env")
    return name


def chat(prompt: str, system: str | None = None, model: str | None = None) -> str:
    messages: list[dict[str, str]] = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})
    resp = get_client().chat.completions.create(  # type: ignore[call-overload]
        model=_model(model),
        messages=messages,
        temperature=0,
        # Gemma 4 "thinks" by default over /v1: ~10x slower and not needed here.
        reasoning_effort="none",
    )
    return (resp.choices[0].message.content or "").strip()


def _extract_json(text: str) -> str:
    """Strip ```json fences or surrounding prose the model may add."""
    fenced = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if fenced:
        text = fenced.group(1)
    start, end = text.find("{"), text.rfind("}")
    return text[start : end + 1] if start != -1 and end > start else text


def chat_json(prompt: str, schema: type[T], retries: int = 2, model: str | None = None) -> T:
    """Ask for JSON only, validate with Pydantic, retry with the validation error."""
    system = (
        "Reply with ONE JSON object only, no prose, no code fences. "
        f"It must match this JSON schema:\n{json.dumps(schema.model_json_schema())}"
    )
    current = prompt
    last_error: Exception | None = None
    for _ in range(retries + 1):
        raw = chat(current, system=system, model=model)
        try:
            return schema.model_validate_json(_extract_json(raw))
        except ValidationError as exc:
            last_error = exc
            current = (
                f"{prompt}\n\nYour previous answer was invalid:\n{raw}\n\n"
                f"Validation error:\n{exc}\n\nReturn corrected JSON only."
            )
    raise ValueError(f"chat_json failed after {retries + 1} attempts: {last_error}")
