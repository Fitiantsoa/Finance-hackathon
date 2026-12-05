"""Negotiation criteria of each side: sales margins, trader rules, client limits.

Each scope is stored in two places:
- MongoDB (desk.criteria), or a local JSON file if MongoDB is down: the structured copy the pricing
  code reads, so prices are fast and always the same for the same inputs ("code decides");
- Cognee Cloud, one dataset per actor (sales_criteria, trader_criteria, client_<name>): the agents'
  memory, written in the background through agents.store.note (never blocks, never raises).

Scopes: "sales" (margins per client tier), "trader" (floor margin, axe improvement, concession pace),
"client:<name>" (that client's limits; private to the client side, never used by the bank's pricing).
"""
from __future__ import annotations

import copy
import json
from typing import Any

from engine import audit

COLLECTION = "criteria"
FALLBACK_PATH = audit.RUNTIME_DIR / "criteria.json"

DEFAULTS: dict[str, dict] = {
    "sales": {   # sales margin in pips by client tier: never below min, open at target
        "tier_1": {"min_margin": 0.2, "target_margin": 0.8},
        "tier_2": {"min_margin": 0.5, "target_margin": 1.5},
        "tier_3": {"min_margin": 1.0, "target_margin": 2.5},
    },
    "trader": {
        "floor_margin": 0.3,                 # the trader never goes below this margin (pips)
        "axe_improve": 0.4,                  # better price (pips) when the client's trade reduces our position
        "concessions": [0.0, 0.25, 0.5, 0.75, 1.0],   # share of the way to the floor at each round
    },
}
COGNEE_DATASET = {"sales": "sales_criteria", "trader": "trader_criteria"}


def _dataset(scope: str) -> str:
    return COGNEE_DATASET.get(scope) or "client_" + scope.split(":", 1)[1]


def _read_file() -> dict:
    try:
        return json.loads(FALLBACK_PATH.read_text()) if FALLBACK_PATH.exists() else {}
    except Exception:
        return {}


def get(scope: str) -> dict:
    """Stored criteria merged over the defaults. Never raises."""
    base = copy.deepcopy(DEFAULTS.get(scope, {}))
    stored: dict | None = None
    db = audit._mongo()
    if db is not None:
        try:
            doc = db[COLLECTION].find_one({"scope": scope}, {"_id": 0})
            stored = doc["data"] if doc else None
        except Exception as exc:
            audit._mongo_failed(exc)
    if stored is None:
        stored = _read_file().get(scope)
    for k, v in (stored or {}).items():
        base[k] = {**base[k], **v} if isinstance(base.get(k), dict) and isinstance(v, dict) else v
    return base


def put(scope: str, data: dict, by: str) -> dict:
    """Save one scope (merged over what is stored), audit it and mirror it to Cognee."""
    merged = get(scope)
    for k, v in data.items():
        merged[k] = {**merged[k], **v} if isinstance(merged.get(k), dict) and isinstance(v, dict) else v
    db = audit._mongo()
    saved = False
    if db is not None:
        try:
            db[COLLECTION].update_one({"scope": scope}, {"$set": {"scope": scope, "data": merged}}, upsert=True)
            saved = True
        except Exception as exc:
            audit._mongo_failed(exc)
    if not saved:
        all_ = _read_file()
        all_[scope] = merged
        FALLBACK_PATH.parent.mkdir(parents=True, exist_ok=True)
        FALLBACK_PATH.write_text(json.dumps(all_, indent=2) + "\n")
    actor = "sales" if scope == "sales" else "trader" if scope == "trader" else "client"
    kind = "sales_action" if actor == "sales" else "trader_action" if actor == "trader" else "client_reply"
    client = scope.split(":", 1)[1] if scope.startswith("client:") else None
    private = scope.startswith("client:")          # the client's limits are never shown to the bank
    audit.log_event(kind, None, f"{actor}:{by}",
                    {"action": "set_criteria", "scope": scope, **({} if private else {"data": data})},
                    "Client limits stored (private to the client side)" if private
                    else f"{actor.title()} criteria updated ({scope})", client=client)
    remember(scope, f"{actor} criteria for {scope} set by {by}: {json.dumps(merged)}")
    return merged


def remember(scope: str, text: str) -> None:
    """Background write to Cognee Cloud (no-op when Cognee is not configured)."""
    try:
        from agents import store
        store.note(_dataset(scope), text)
    except Exception:
        pass


def reset() -> None:
    db = audit._mongo()
    if db is not None:
        try:
            db[COLLECTION].delete_many({})
        except Exception as exc:
            audit._mongo_failed(exc)
    FALLBACK_PATH.unlink(missing_ok=True)


# --- Readers used by the bank side ------------------------------------------------------

def sales_margins(tier: int) -> tuple[float, float]:
    t = get("sales").get(f"tier_{int(tier)}", DEFAULTS["sales"]["tier_2"])
    return float(t["min_margin"]), float(t["target_margin"])


def trader_rules() -> dict[str, Any]:
    return get("trader")
