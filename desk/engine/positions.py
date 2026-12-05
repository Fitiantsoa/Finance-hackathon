"""The trader's book: the bank's net position per currency, in millions (positive = long).

Stored in MongoDB (desk.positions), with a local JSON file when MongoDB is unreachable, like the audit.
Seeded from agents/private/trader_private.json the first time. INTERNAL ONLY: the trader agent reads it
to find its axe; it is never sent to the client or the negotiator. Every change is audited.
"""
from __future__ import annotations

import json
from pathlib import Path

from engine import audit

COLLECTION = "positions"
FALLBACK_PATH = audit.RUNTIME_DIR / "positions.json"
SEED_PATH = Path(__file__).resolve().parent.parent / "agents" / "private" / "trader_private.json"
AXE_MIN_M = 25.0        # a position at least this big gives the trader an axe


def _seed() -> dict[str, float]:
    try:
        return {k: float(v) for k, v in json.loads(SEED_PATH.read_text()).get("positions_millions", {}).items()}
    except Exception:
        return {}


def get_positions() -> dict[str, float]:
    """{currency: millions}. Never raises."""
    db = audit._mongo()
    if db is not None:
        try:
            docs = list(db[COLLECTION].find({}, {"_id": 0}))
            if docs:
                return {d["ccy"]: float(d["millions"]) for d in docs}
            seed = _seed()
            for ccy, m in seed.items():
                db[COLLECTION].update_one({"ccy": ccy}, {"$set": {"ccy": ccy, "millions": m}}, upsert=True)
            return seed
        except Exception as exc:
            audit._mongo_failed(exc)
    try:
        if FALLBACK_PATH.exists():
            return {k: float(v) for k, v in json.loads(FALLBACK_PATH.read_text()).items()}
    except Exception:
        pass
    return _seed()


def set_position(ccy: str, millions: float, by: str) -> dict[str, float]:
    """Trader updates the book. Audited as a trader_action."""
    ccy = ccy.upper()
    old = get_positions()
    db = audit._mongo()
    saved = False
    if db is not None:
        try:
            db[COLLECTION].update_one({"ccy": ccy}, {"$set": {"ccy": ccy, "millions": float(millions)}}, upsert=True)
            saved = True
        except Exception as exc:
            audit._mongo_failed(exc)
    new = {**old, ccy: float(millions)}
    if not saved:
        FALLBACK_PATH.parent.mkdir(parents=True, exist_ok=True)
        FALLBACK_PATH.write_text(json.dumps(new, indent=2) + "\n")
    audit.log_event("trader_action", None, f"trader:{by}",
                    {"action": "set_position", "ccy": ccy, "old": old.get(ccy, 0.0), "new": float(millions)},
                    f"Trader set {ccy} position {old.get(ccy, 0.0):+g}m -> {float(millions):+g}m")
    return new


def reset_positions() -> None:
    """Full demo reset: back to the seed book."""
    db = audit._mongo()
    if db is not None:
        try:
            db[COLLECTION].delete_many({})
        except Exception as exc:
            audit._mongo_failed(exc)
    FALLBACK_PATH.unlink(missing_ok=True)


def net_base_position(pair: str, book: dict[str, float] | None = None) -> float:
    """Net exposure to the pair's base currency: long base or short quote both mean 'long the pair'."""
    book = get_positions() if book is None else book
    return book.get(pair[:3], 0.0) - book.get(pair[3:], 0.0)


def axe_for(pair: str, book: dict[str, float] | None = None) -> tuple[str | None, float]:
    """('sell' | 'buy' | None, size in millions): what the bank would like to do in this pair."""
    net = net_base_position(pair, book)
    if net >= AXE_MIN_M:
        return "sell", net
    if net <= -AXE_MIN_M:
        return "buy", -net
    return None, abs(net)
