"""Provable Chinese wall: tamper-evident, hash-chained audit log + revenue counter.

Each record stores   hash = sha256(prev_hash + canonical JSON of the record)
and the fingerprint of the code that made the decision (agents/ + engine/ sources).
Edit, delete or reorder any record and verify() points at the first broken link.

Storage: MongoDB Atlas collection `audit_chain` when MONGODB_URI is set, else a local
file (engine/state/audit_chain.jsonl) so the demo always works.

Use from the engine (Person B):
    from engine import audit_chain
    audit_chain.append("constraints", {"rfq_id": ..., "constraints": [c.model_dump() for c in cs]})
    audit_chain.append("deal_won", {"rfq_id": ..., "client": ..., "margin_pips": m, "pnl_usd": breakdown.margin_pnl_usd})
    audit_chain.verify()   -> {"ok": True, "checked": 12, ...}
    audit_chain.revenue()  -> {"pnl_usd": 4630.0, "deals_won": 2, ...}
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any

from shared.config import ROOT, settings

GENESIS = "0" * 64
COLLECTION = "audit_chain"
LOCAL_FILE = Path(__file__).resolve().parent / "state" / "audit_chain.jsonl"


# ------------------------------------------------------------------ fingerprints
@lru_cache(maxsize=1)
def code_fingerprint() -> str:
    """sha256 of the decision code. In production this runs inside an Oasis ROFL enclave,
    whose attestation proves this exact code produced each decision."""
    h = hashlib.sha256()
    for folder in ("agents", "engine"):
        for f in sorted((ROOT / folder).glob("*.py")):
            h.update(f.name.encode())
            h.update(f.read_bytes())
    return h.hexdigest()[:16]


def _canonical(record: dict) -> str:
    body = {k: v for k, v in record.items() if k not in ("hash", "_id")}
    return json.dumps(body, sort_keys=True, default=str, separators=(",", ":"))


def _hash(prev_hash: str, record: dict) -> str:
    return hashlib.sha256((prev_hash + _canonical(record)).encode()).hexdigest()


# ------------------------------------------------------------------ storage
def _mongo():
    if not settings.mongodb_uri:
        return None
    try:
        from engine.audit import get_collection
        col = get_collection(COLLECTION)
        col.estimated_document_count()  # fails fast if Atlas is unreachable
        return col
    except Exception:
        return None


def _all() -> list[dict]:
    col = _mongo()
    if col is not None:
        return list(col.find({}, {"_id": 0}).sort("seq", 1))
    if not LOCAL_FILE.exists():
        return []
    return [json.loads(line) for line in LOCAL_FILE.read_text().splitlines() if line.strip()]


def _write(record: dict) -> None:
    col = _mongo()
    if col is not None:
        col.insert_one(dict(record))
        return
    LOCAL_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(LOCAL_FILE, "a") as f:
        f.write(json.dumps(record, default=str) + "\n")


def storage() -> str:
    return "mongodb_atlas" if _mongo() is not None else "local_file"


# ------------------------------------------------------------------ API
def append(kind: str, payload: dict[str, Any]) -> dict:
    chain = _all()
    prev = chain[-1]["hash"] if chain else GENESIS
    record = {"seq": len(chain) + 1, "kind": kind, "payload": payload,
              "at": datetime.now(timezone.utc).isoformat(), "code_version": code_fingerprint(),
              "prev_hash": prev}
    record["hash"] = _hash(prev, record)
    _write(record)
    return record


def verify() -> dict:
    """Recompute every link. Returns the first broken record if anything was changed."""
    prev = GENESIS
    chain = _all()
    for i, rec in enumerate(chain, start=1):
        if rec.get("seq") != i or rec.get("prev_hash") != prev or _hash(prev, rec) != rec.get("hash"):
            return {"ok": False, "checked": len(chain), "broken_at": rec.get("seq", i),
                    "message": f"Record {rec.get('seq', i)} was altered: the chain is broken from here.",
                    "storage": storage()}
        prev = rec["hash"]
    return {"ok": True, "checked": len(chain), "head": prev[:16], "storage": storage(),
            "message": f"{len(chain)} records verified, chain intact."}


def revenue() -> dict:
    """Live revenue counter from the (verified) chain."""
    won = [r["payload"] for r in _all() if r["kind"] == "deal_won"]
    auto = sum(1 for r in _all() if r["kind"] == "decision" and r["payload"].get("status") == "AUTO_QUOTE")
    return {"pnl_usd": round(sum(p.get("pnl_usd", 0) for p in won), 2), "deals_won": len(won),
            "auto_quotes": auto, "chain_ok": verify()["ok"]}


def reset() -> None:
    """Demo only: start a new chain."""
    col = _mongo()
    if col is not None:
        col.delete_many({})
    elif LOCAL_FILE.exists():
        LOCAL_FILE.write_text("")
