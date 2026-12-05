"""Private memory per agent (local JSON, deterministic for the demo) + optional Cognee mirror.

- Seed files: agents/private/<agent>_private.json (read-only, in git)
- Runtime state: agents/state/ (gitignored): learning, sales preferences, open RFQs, deal room
- Cognee: if COGNEE_API_KEY is set, notes are mirrored to the agent's own Cognee dataset in a
  background thread, so a slow or failing Cognee never blocks or breaks the desk.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
from datetime import datetime, timezone
from pathlib import Path

from shared.config import DATA_DIR, settings

log = logging.getLogger(__name__)

HERE = Path(__file__).resolve().parent
PRIVATE_DIR = HERE / "private"
STATE_DIR = HERE / "state"
_lock = threading.Lock()
_pending: list[threading.Thread] = []   # background Cognee syncs (see flush)


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def private(agent: str) -> dict:
    """An agent's own private seed memory. Agents only ever open their own."""
    return json.loads((PRIVATE_DIR / f"{agent}_private.json").read_text())


def clients() -> dict:
    return json.loads((DATA_DIR / "clients.json").read_text())


# ---------------------------------------------------------------- runtime state
def _path(name: str) -> Path:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    return STATE_DIR / f"{name}.json"


def load(name: str) -> dict:
    p = _path(name)
    return json.loads(p.read_text()) if p.exists() else {}


def save(name: str, data: dict) -> None:
    with _lock:
        _path(name).write_text(json.dumps(data, indent=2, default=str))


def reset_state() -> None:
    """Forget everything learned (start of every demo run). Overwrites, never deletes."""
    for name in ("learning", "sales_preferences", "rfqs", "deal_room", "notes"):
        save(name, {})


def remember_rfq(rfq_id: str, client: str, info: dict) -> None:
    data = load("rfqs")
    data[rfq_id] = {"client": client, **info, "at": now()}
    save("rfqs", data)


def rfq_client(rfq_id: str) -> str | None:
    return load("rfqs").get(rfq_id, {}).get("client")


def publish(rfq_id: str, entry: dict) -> None:
    """Shared deal room: published constraints only, never private data."""
    data = load("deal_room")
    data.setdefault(rfq_id, []).append({**entry, "at": now()})
    save("deal_room", data)


def deal_room(rfq_id: str | None = None) -> dict | list:
    data = load("deal_room")
    return data.get(rfq_id, []) if rfq_id else data


# ---------------------------------------------------------------- Cognee mirror
def _cognee_enabled() -> bool:
    return bool(settings.cognee_api_key) and os.getenv("USE_COGNEE", "true").lower() in {"1", "true", "yes"}


def note(dataset: str, text: str, session_id: str | None = None, improve: bool = False) -> None:
    """Write a free-text memory note: local log always, Cognee in the background if enabled."""
    data = load("notes")
    data.setdefault(dataset, []).append({"text": text, "session_id": session_id, "at": now()})
    save("notes", data)
    if not _cognee_enabled():
        return

    async def _job():
        from . import memory  # imports cognee lazily
        await memory.connect()
        await memory.remember(text, dataset, session_id=session_id)
        if improve:
            await memory.improve(dataset, session_ids=[session_id] if session_id else None)

    def _run():
        try:
            asyncio.run(_job())
        except Exception as exc:  # never break the desk because of memory sync
            log.warning("Cognee sync failed for %s: %s", dataset, exc)

    t = threading.Thread(target=_run, daemon=True)
    t.start()
    _pending.append(t)


def flush(timeout: float = 30.0) -> None:
    """Wait for background Cognee syncs (call at the end of short scripts)."""
    for t in list(_pending):
        t.join(timeout)
    _pending.clear()
