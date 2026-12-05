"""Paths and environment settings for Person A's side."""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MOCK_DIR = ROOT / "mock_data"
PRIVATE_SEED_DIR = MOCK_DIR / "private"
STATE_DIR = ROOT / "state"          # runtime copies of each agent's memory (gitignored)


def _load_dotenv() -> None:
    """Load .env without needing python-dotenv. Existing env vars win."""
    env_file = ROOT / ".env"
    if not env_file.exists():
        return
    for line in env_file.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


_load_dotenv()

# LLM: Gemma via Ollama's OpenAI-compatible endpoint (no key needed).
# USE_LLM=0 forces the regex/template fallbacks (USE_GEMINI is the legacy name, still honoured).
OLLAMA_BASE_URL = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434/v1")
GEMMA_MODEL = os.getenv("GEMMA_MODEL", "gemma4:26b")
LLM_TIMEOUT = float(os.getenv("LLM_TIMEOUT", "60"))
USE_LLM = os.getenv("USE_LLM", os.getenv("USE_GEMINI", "1")) == "1"

COGNEE_SERVICE_URL = os.getenv("COGNEE_SERVICE_URL", "")
COGNEE_API_KEY = os.getenv("COGNEE_API_KEY", "")
USE_COGNEE = os.getenv("USE_COGNEE", "0") == "1"
