"""Append-only audit trail: MongoDB Atlas, with a local file fallback. Owner: Person B.

Every decision by an agent or a human is recorded: who, what, when and why. Internal only:
events may hold private agent data (constraints, skew, floor, target) and must never be sent
to the client or the negotiator. Nothing here may crash the app: if MongoDB is unreachable,
events go to data/audit_fallback.jsonl and reads merge both sources.
"""
from __future__ import annotations

import json
import os
from datetime import date, datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any

from pydantic import BaseModel
from pymongo import MongoClient
from pymongo.collection import Collection

from shared.config import DATA_DIR, settings

DB_NAME = "desk"
AUDIT_COLLECTION = "audit"
FEEDBACK_COLLECTION = "feedback_requests"
MONGO_TIMEOUT_MS = 2000

# Tests point DESK_RUNTIME_DIR at a temp folder so they never touch data/.
RUNTIME_DIR = Path(os.getenv("DESK_RUNTIME_DIR", str(DATA_DIR)))
AUDIT_FALLBACK_PATH = RUNTIME_DIR / "audit_fallback.jsonl"
FEEDBACK_FALLBACK_PATH = RUNTIME_DIR / "feedback_requests.json"

KINDS = {"message_received", "rfq_parsed", "constraints", "checks", "conflict", "preference_applied",
         "decision", "offer", "client_reply", "guardrail", "sales_action", "trader_action", "outcome",
         "feedback", "market", "error"}

_db = None                 # pymongo Database once connected
_mongo_down = False        # set after the first failure: stop trying, use the file
_warned = False


# --- MongoDB (lazy, never raises) -----------------------------------------------------

@lru_cache(maxsize=1)
def get_client() -> MongoClient:
    if not settings.mongodb_uri:
        raise RuntimeError("MONGODB_URI is not set in .env")
    return MongoClient(settings.mongodb_uri, serverSelectionTimeoutMS=MONGO_TIMEOUT_MS)


def get_collection(name: str = AUDIT_COLLECTION) -> Collection:
    """Direct access (used by scripts/check_setup.py). Raises if MongoDB is not configured."""
    return get_client()[DB_NAME][name]


def _warn_once(reason: str) -> None:
    global _warned
    if not _warned:
        _warned = True
        print(f"[audit] MongoDB unavailable ({reason}); writing to {AUDIT_FALLBACK_PATH.name} instead.")


def _mongo():
    """The database, or None (MongoDB not configured or unreachable)."""
    global _db, _mongo_down
    if _db is not None or _mongo_down:
        return _db
    try:
        db = get_client()[DB_NAME]
        db.command("ping")
        try:
            db[AUDIT_COLLECTION].create_index("rfq_id")
            db[AUDIT_COLLECTION].create_index("ts")
        except Exception:
            pass
        _db = db
    except Exception as exc:
        _mongo_down = True
        _warn_once(str(exc).splitlines()[0][:120])
    return _db


def _mongo_failed(exc: Exception) -> None:
    global _db, _mongo_down
    _db, _mongo_down = None, True
    _warn_once(str(exc).splitlines()[0][:120])


def reset_backend() -> None:
    """Forget the connection state (tests)."""
    global _db, _mongo_down, _warned
    _db, _mongo_down, _warned = None, False, False


# --- Events ---------------------------------------------------------------------------

def _jsonable(x: Any) -> Any:
    if isinstance(x, BaseModel):
        return x.model_dump(mode="json")
    if isinstance(x, dict):
        return {str(k): _jsonable(v) for k, v in x.items()}
    if isinstance(x, (list, tuple, set)):
        return [_jsonable(v) for v in x]
    if isinstance(x, (datetime, date)):
        return x.isoformat()
    if x is None or isinstance(x, (str, int, float, bool)):
        return x
    return str(x)


def log_event(kind: str, rfq_id: str | None, actor: str, payload: Any = None, summary: str = "",
              client: str | None = None) -> None:
    """Append one event. Never raises."""
    try:
        doc = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "kind": kind if kind in KINDS else f"unknown:{kind}",
            "rfq_id": rfq_id,
            "client": client,
            "actor": actor,
            "summary": summary,
            "payload": _jsonable(payload if payload is not None else {}),
        }
        db = _mongo()
        if db is not None:
            try:
                db[AUDIT_COLLECTION].insert_one(dict(doc))   # copy: insert_one adds _id
                return
            except Exception as exc:
                _mongo_failed(exc)
        AUDIT_FALLBACK_PATH.parent.mkdir(parents=True, exist_ok=True)
        with AUDIT_FALLBACK_PATH.open("a") as f:
            f.write(json.dumps(doc) + "\n")
    except Exception as exc:   # the audit must never break the desk
        print(f"[audit] could not record {kind}: {exc}")


def _all_events(rfq_id: str | None, kinds: set[str] | None) -> list[dict]:
    events: list[dict] = []
    db = _mongo()
    if db is not None:
        try:
            query: dict = {}
            if rfq_id is not None:
                query["rfq_id"] = rfq_id
            if kinds:
                query["kind"] = {"$in": sorted(kinds)}
            events += list(db[AUDIT_COLLECTION].find(query, {"_id": 0}))
        except Exception as exc:
            _mongo_failed(exc)
    if AUDIT_FALLBACK_PATH.exists():
        for line in AUDIT_FALLBACK_PATH.read_text().splitlines():
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if (rfq_id is None or e.get("rfq_id") == rfq_id) and (not kinds or e.get("kind") in kinds):
                events.append(e)
    return events


def get_events(rfq_id: str | None = None, kinds: list[str] | None = None, limit: int = 200) -> list[dict]:
    """Newest first."""
    events = _all_events(rfq_id, set(kinds) if kinds else None)
    return sorted(events, key=lambda e: e.get("ts", ""), reverse=True)[:limit]


def get_timeline(rfq_id: str) -> list[dict]:
    """Oldest first: replays one negotiation."""
    return sorted(_all_events(rfq_id, None), key=lambda e: e.get("ts", ""))


def recent_events(limit: int = 50) -> list[dict]:
    return get_events(limit=limit)


# --- Feedback requests (one per client per day) ---------------------------------------

def _day(day: date | str) -> str:
    return day.isoformat() if isinstance(day, date) else str(day)


def _read_feedback_file() -> dict[str, list[str]]:
    try:
        return json.loads(FEEDBACK_FALLBACK_PATH.read_text()) if FEEDBACK_FALLBACK_PATH.exists() else {}
    except Exception:
        return {}


def has_feedback_request(client: str, day: date | str) -> bool:
    d = _day(day)
    db = _mongo()
    if db is not None:
        try:
            if db[FEEDBACK_COLLECTION].find_one({"client": client, "day": d}):
                return True
        except Exception as exc:
            _mongo_failed(exc)
    return d in _read_feedback_file().get(client, [])


def mark_feedback_request(client: str, day: date | str) -> None:
    d = _day(day)
    try:
        db = _mongo()
        if db is not None:
            try:
                db[FEEDBACK_COLLECTION].update_one({"client": client, "day": d},
                                                   {"$set": {"client": client, "day": d}}, upsert=True)
                return
            except Exception as exc:
                _mongo_failed(exc)
        data = _read_feedback_file()
        if d not in data.setdefault(client, []):
            data[client].append(d)
        FEEDBACK_FALLBACK_PATH.parent.mkdir(parents=True, exist_ok=True)
        FEEDBACK_FALLBACK_PATH.write_text(json.dumps(data, indent=2) + "\n")
    except Exception as exc:
        print(f"[audit] could not store the feedback request: {exc}")


def clear_feedback_requests() -> None:
    """Demo reset only (the audit events themselves are never deleted)."""
    db = _mongo()
    if db is not None:
        try:
            db[FEEDBACK_COLLECTION].delete_many({})
        except Exception as exc:
            _mongo_failed(exc)
    FEEDBACK_FALLBACK_PATH.unlink(missing_ok=True)


def mongo_status() -> str:
    return "connected" if _mongo() is not None else "fallback"


def archive_trail() -> str:
    """Demo full reset: start a fresh trail WITHOUT deleting anything. The local file is renamed and
    the MongoDB collection is renamed to audit_archive_<timestamp>."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    db = _mongo()
    if db is not None:
        try:
            if db[AUDIT_COLLECTION].estimated_document_count():
                db[AUDIT_COLLECTION].rename(f"{AUDIT_COLLECTION}_archive_{stamp}")
        except Exception as exc:
            _mongo_failed(exc)
    if AUDIT_FALLBACK_PATH.exists():
        AUDIT_FALLBACK_PATH.rename(AUDIT_FALLBACK_PATH.with_name(f"audit_archive_{stamp}.jsonl"))
    return stamp
