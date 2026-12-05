"""Audit log in MongoDB Atlas. Owner: Person B."""
from __future__ import annotations

from datetime import datetime, timezone
from functools import lru_cache
from typing import Any

from pymongo import MongoClient
from pymongo.collection import Collection

from shared.config import settings

DB_NAME = "desk"
AUDIT_COLLECTION = "audit"


@lru_cache(maxsize=1)
def get_client() -> MongoClient:
    if not settings.mongodb_uri:
        raise RuntimeError("MONGODB_URI is not set in .env")
    return MongoClient(settings.mongodb_uri, serverSelectionTimeoutMS=5000)


def get_collection(name: str = AUDIT_COLLECTION) -> Collection:
    return get_client()[DB_NAME][name]


def log_event(kind: str, payload: dict[str, Any]) -> str:
    doc = {"kind": kind, "payload": payload, "at": datetime.now(timezone.utc)}
    return str(get_collection().insert_one(doc).inserted_id)


def recent_events(limit: int = 50) -> list[dict[str, Any]]:
    docs = get_collection().find({}, {"_id": 0}).sort("at", -1).limit(limit)
    return [{**d, "at": d["at"].isoformat()} for d in docs]
