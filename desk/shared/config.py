"""Loads desk/.env and exposes settings. Never print secret values."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"

load_dotenv(ROOT / ".env")  # existing environment variables win


def _flag(name: str, default: str = "false") -> bool:
    return os.getenv(name, default).strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    gemma_model: str = os.getenv("GEMMA_MODEL", "")
    ollama_base_url: str = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434/v1")
    cognee_service_url: str = os.getenv("COGNEE_SERVICE_URL", "")
    cognee_api_key: str = os.getenv("COGNEE_API_KEY", "")
    mongodb_uri: str = os.getenv("MONGODB_URI", "")
    use_fake_agents: bool = _flag("USE_FAKE_AGENTS", "true")
    api_url: str = os.getenv("API_URL", "http://localhost:8000")  # optional, used by the UI


settings = Settings()

REQUIRED_ENV = ["GEMMA_MODEL", "OLLAMA_BASE_URL", "COGNEE_SERVICE_URL", "COGNEE_API_KEY", "MONGODB_URI"]
