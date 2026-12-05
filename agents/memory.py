"""One private memory per agent.

Structured facts (numbers the code decides on) live in a local JSON state file per agent,
seeded from mock_data/private/. That keeps the demo deterministic.

When USE_COGNEE=1, every memory write is ALSO sent to Cognee (one dataset per agent),
so you can show recall / improve on the Cognee side. If Cognee fails, the app keeps working.

Privacy rule: an agent only ever opens its OWN dataset. The negotiator has no AgentMemory at all.
"""
from __future__ import annotations

import asyncio
import json
import logging
import shutil
import threading
from datetime import datetime, timezone

from . import config

log = logging.getLogger(__name__)

DATASETS = ["trader_private", "relationship_private", "risk_private", "revenue_private"]


# ---------------------------------------------------------------- local state
def reset_state() -> None:
    """Copy the seed files into state/ again (start of every demo run)."""
    config.STATE_DIR.mkdir(parents=True, exist_ok=True)
    for name in DATASETS:  # overwrite in place (no deletes needed)
        (config.STATE_DIR / f"{name}.json").write_text((config.PRIVATE_SEED_DIR / f"{name}.json").read_text())
    (config.STATE_DIR / "deal_room.jsonl").write_text("")


class AgentMemory:
    def __init__(self, dataset: str):
        if dataset not in DATASETS:
            raise ValueError(f"unknown dataset {dataset}")
        self.dataset = dataset
        self.path = config.STATE_DIR / f"{dataset}.json"
        if not self.path.exists():
            config.STATE_DIR.mkdir(parents=True, exist_ok=True)
            shutil.copy(config.PRIVATE_SEED_DIR / f"{dataset}.json", self.path)

    def load(self) -> dict:
        return json.loads(self.path.read_text())

    def save(self, data: dict) -> None:
        self.path.write_text(json.dumps(data, indent=2))

    def remember(self, text: str, session_id: str | None = None) -> None:
        """Free-text memory (negotiation notes, feedback). Local log + Cognee if enabled."""
        data = self.load()
        data.setdefault("notes", []).append(
            {"text": text, "session_id": session_id, "at": datetime.now(timezone.utc).isoformat()}
        )
        self.save(data)
        cognee_remember(text, self.dataset, session_id)

    def recall(self, query: str, limit: int = 5) -> list[str]:
        results = cognee_recall(query, self.dataset)
        if results:
            return results[:limit]
        words = {w.lower() for w in query.split() if len(w) > 2}
        notes = [n["text"] for n in self.load().get("notes", [])]
        scored = sorted(notes, key=lambda t: -sum(w in t.lower() for w in words))
        return [t for t in scored if any(w in t.lower() for w in words)][:limit]


# ---------------------------------------------------------------- deal room
def publish_to_deal_room(entry: dict) -> None:
    """Shared, non-confidential log of published constraints (what the UI shows)."""
    config.STATE_DIR.mkdir(parents=True, exist_ok=True)
    with open(config.STATE_DIR / "deal_room.jsonl", "a") as f:
        f.write(json.dumps(entry) + "\n")


def read_deal_room(rfq_id: str | None = None) -> list[dict]:
    path = config.STATE_DIR / "deal_room.jsonl"
    if not path.exists():
        return []
    rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    return [r for r in rows if rfq_id is None or r.get("rfq_id") == rfq_id]


# ---------------------------------------------------------------- Cognee bridge
_cognee_ready = False


def _run(coro):
    """Run an async Cognee call from sync code, even inside a running event loop."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    box: dict = {}
    t = threading.Thread(target=lambda: box.setdefault("r", asyncio.run(coro)))
    t.start()
    t.join()
    return box.get("r")


def _ensure_cognee() -> bool:
    global _cognee_ready
    if not config.USE_COGNEE:
        return False
    if _cognee_ready:
        return True
    try:
        import cognee
        _run(cognee.serve())  # reads COGNEE_SERVICE_URL / COGNEE_API_KEY
        _cognee_ready = True
    except Exception as exc:
        log.warning("Cognee unavailable, local memory only: %s", exc)
    return _cognee_ready


def cognee_remember(text: str, dataset: str, session_id: str | None = None) -> None:
    if not _ensure_cognee():
        return
    try:
        import cognee
        if session_id:
            try:
                _run(cognee.remember(text, dataset_name=dataset, session_id=session_id))
                return
            except TypeError:
                pass  # this SDK version has no session_id argument
        _run(cognee.remember(text, dataset_name=dataset))
    except Exception as exc:
        log.warning("cognee.remember failed: %s", exc)


def cognee_recall(query: str, dataset: str) -> list[str]:
    if not _ensure_cognee():
        return []
    try:
        import cognee
        try:
            res = _run(cognee.recall(query_text=query, datasets=[dataset]))
        except TypeError:
            res = _run(cognee.recall(query_text=query))
        return [str(r) for r in (res or [])]
    except Exception as exc:
        log.warning("cognee.recall failed: %s", exc)
        return []


def cognee_improve(dataset: str, session_id: str | None = None) -> bool:
    """Ask Cognee to enrich / review the graph (conflict review, superseded facts)."""
    if not _ensure_cognee():
        return False
    try:
        import cognee
        for kwargs in ({"dataset_name": dataset, "session_id": session_id}, {"dataset_name": dataset}, {}):
            kwargs = {k: v for k, v in kwargs.items() if v is not None}
            try:
                _run(cognee.improve(**kwargs))
                return True
            except TypeError:
                continue
    except Exception as exc:
        log.warning("cognee.improve failed: %s", exc)
    return False
