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

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
USE_GEMINI = os.getenv("USE_GEMINI", "1") == "1" and bool(GEMINI_API_KEY)

COGNEE_SERVICE_URL = os.getenv("COGNEE_SERVICE_URL", "")
COGNEE_API_KEY = os.getenv("COGNEE_API_KEY", "")
USE_COGNEE = os.getenv("USE_COGNEE", "0") == "1"
