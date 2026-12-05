"""Conflicts between agents, sales decisions and learned sales preferences. Owner: Person B.

Two kinds of conflict:
  commercial  the zone of agreement is empty (highest agent floor > lowest agent target)
  data        an agent reason starts with "CONFLICT:" (contradictory facts in its memory)
Segregation of duties: sales decides commercial matters only. A conflict that involves the
risk agent, or whose text mentions credit / limit / kyc / sanction / veto, is a risk conflict:
BLOCKED "Pending risk review", never resolved by sales, never learned.

Sales decisions are stored as preferences in data/sales_preferences.json and re-applied by the
arbiter to comparable later requests (same client and conflict type, not expired, not revoked,
material change rule on notional and tenor).
"""
from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, Field

from agents import record_sales_decision
from engine import audit
from engine.pricing import MARGIN_RANGE_BY_TIER
from shared.contracts import RFQ, Constraint

if TYPE_CHECKING:
    from engine.arbiter import ArbiterResult
    from engine.negotiation import Negotiation

# --- Constants ------------------------------------------------------------------------

MIN_MARGIN_PIPS = 0.1
PREFERENCE_TTL_DAYS = 30
MATERIALITY_NOTIONAL_FACTOR = 2.0       # notional may be at most 2x the one decided on
MATERIALITY_TENOR_STEPS = 1             # tenor may be at most 1 step longer
TENOR_ORDER = ["SPOT", "1W", "1M", "3M", "1Y"]
RISK_AGENT = "risk"
RISK_KEYWORDS = ("credit", "limit", "kyc", "sanction", "veto")
CONFLICT_PREFIX = "CONFLICT:"
PENDING_RISK_REVIEW = "Pending risk review"

PREFERENCES_PATH = audit.RUNTIME_DIR / "sales_preferences.json"   # data/ unless DESK_RUNTIME_DIR is set

COMMERCIAL_CHOICES = {"relationship_first", "margin_first", "custom"}
DATA_CHOICES = {"use_newer", "use_older", "custom"}

# "tier tier1 (note 2026-01-10) vs tier3 (note 2026-11-15)"
FACTS_RE = re.compile(r"^(?P<subject>\S+)\s+(?P<a>\S+)\s*\(note\s+(?P<da>\d{4}-\d{2}-\d{2})\)\s+vs\s+"
                      r"(?P<b>\S+)\s*\(note\s+(?P<db>\d{4}-\d{2}-\d{2})\)")


class Conflict(BaseModel):
    id: str
    rfq_id: str
    client: str
    kind: Literal["commercial", "data", "risk"]
    origin: Literal["commercial", "data"]      # where it was detected (a risk conflict can be either)
    conflict_type: str
    agents_involved: list[str]
    details: dict
    notional: float
    tenor: str
    created_at: datetime
    status: Literal["open", "resolved", "auto_resolved", "blocked"] = "open"


class SalesPreference(BaseModel):
    client: str
    conflict_type: str
    choice: str
    floor: float | None = None      # custom only
    target: float | None = None     # custom only
    decided_by: str
    decided_at: datetime
    notional_at_decision: float
    tenor_at_decision: str
    expires_at: datetime
    times_applied: int = 0
    revoked: bool = False
    revoked_by: str | None = None
    revoked_at: datetime | None = None


# --- Detection ------------------------------------------------------------------------

def _now(now: datetime | None) -> datetime:
    return now or datetime.now(timezone.utc)


def _subject(text: str) -> str:
    words = text.strip().split()
    return re.sub(r"[^a-z0-9_]", "", words[0].lower()) if words else "unknown"


def _is_risk_text(text: str) -> bool:
    t = text.lower()
    return any(k in t for k in RISK_KEYWORDS)


def _parse_facts(text: str) -> dict | None:
    m = FACTS_RE.match(text.strip())
    if not m:
        return None
    a = {"value": m.group("a"), "date": m.group("da")}
    b = {"value": m.group("b"), "date": m.group("db")}
    older, newer = sorted([a, b], key=lambda f: f["date"])
    return {"older": older, "newer": newer}


def build_conflict(rfq: RFQ, constraints: list[Constraint], now: datetime | None = None) -> Conflict | None:
    """Data conflicts (CONFLICT: reasons) first, then commercial (empty zone of agreement)."""
    now = _now(now)
    base = dict(id=uuid.uuid4().hex[:8], rfq_id=rfq.id, client=rfq.client, notional=rfq.notional,
                tenor=rfq.tenor, created_at=now)

    flagged = [c for c in constraints if (c.reason or "").startswith(CONFLICT_PREFIX)]
    if flagged:
        texts = {c.agent: c.reason[len(CONFLICT_PREFIX):].strip() for c in flagged}
        risky = [c for c in flagged if c.agent == RISK_AGENT or _is_risk_text(texts[c.agent])]
        main = risky[0] if risky else flagged[0]
        text = texts[main.agent]
        subject = _subject(text)
        details = {"text": text, "subject": subject, "facts": _parse_facts(text), "all": texts}
        if risky:
            return Conflict(**base, kind="risk", origin="data", conflict_type=f"risk:{subject}",
                            agents_involved=[c.agent for c in flagged], details=details, status="blocked")
        return Conflict(**base, kind="data", origin="data", conflict_type=f"data:{subject}",
                        agents_involved=[c.agent for c in flagged], details=details)

    floors = [c for c in constraints if c.floor is not None]
    targets = [c for c in constraints if c.target is not None]
    if not floors or not targets:
        return None
    high = max(floors, key=lambda c: c.floor)
    low = min(targets, key=lambda c: c.target)
    if high.floor <= low.target:
        return None
    agents = sorted({high.agent, low.agent})
    details = {
        "agents": {c.agent: {"floor": c.floor, "target": c.target} for c in constraints
                   if c.floor is not None or c.target is not None},
        "highest_floor": high.floor, "highest_floor_agent": high.agent,
        "lowest_target": low.target, "lowest_target_agent": low.agent,
        "lowest_floor": min(c.floor for c in floors),
    }
    if RISK_AGENT in agents:
        return Conflict(**base, kind="risk", origin="commercial", conflict_type="risk:margin",
                        agents_involved=agents, details=details, status="blocked")
    return Conflict(**base, kind="commercial", origin="commercial", conflict_type="margin:" + "_vs_".join(agents),
                    agents_involved=agents, details=details)


# --- Choices --------------------------------------------------------------------------

def _tier_of(value: str) -> int:
    m = re.search(r"([123])", value)
    if not m:
        raise ValueError(f"cannot read a tier from {value!r}")
    return int(m.group(1))


def _hard_limits(floor: float, target: float) -> tuple[float, float]:
    floor = max(round(floor, 6), MIN_MARGIN_PIPS)
    return floor, max(round(target, 6), floor)


def range_for_choice(conflict: Conflict, choice: str, floor: float | None = None,
                     target: float | None = None) -> tuple[float, float]:
    """Margin range (floor, target) in pips for a sales choice. Raises ValueError if not allowed."""
    if conflict.kind == "risk":
        raise ValueError(f"{PENDING_RISK_REVIEW}: sales cannot resolve a risk conflict")
    allowed = COMMERCIAL_CHOICES if conflict.kind == "commercial" else DATA_CHOICES
    if choice not in allowed:
        raise ValueError(f"choice {choice!r} not allowed for a {conflict.kind} conflict ({sorted(allowed)})")

    if choice == "custom":
        if floor is None or target is None:
            raise ValueError("custom needs floor and target")
        if floor < MIN_MARGIN_PIPS:
            raise ValueError(f"floor {floor} is below the minimum margin {MIN_MARGIN_PIPS} pip")
        if target < floor:
            raise ValueError(f"target {target} is below floor {floor}")
        return round(floor, 6), round(target, 6)

    d = conflict.details
    if choice == "relationship_first":
        # Ignore the higher floors: from the lowest agent floor (capped at the lowest target).
        return _hard_limits(min(d["lowest_floor"], d["lowest_target"]), d["lowest_target"])
    if choice == "margin_first":
        # Never below the strictest floor.
        return _hard_limits(d["highest_floor"], max(d["highest_floor"], d["lowest_target"]))

    facts = d.get("facts")
    if not facts or d.get("subject") != "tier":
        raise ValueError("use_newer / use_older need two dated tier facts; use custom")
    fact = facts["newer"] if choice == "use_newer" else facts["older"]
    return _hard_limits(*MARGIN_RANGE_BY_TIER[_tier_of(fact["value"])])


# --- Preference store (data/sales_preferences.json) -----------------------------------

def _load() -> list[SalesPreference]:
    if not PREFERENCES_PATH.exists():
        return []
    return [SalesPreference(**p) for p in json.loads(PREFERENCES_PATH.read_text() or "[]")]


def _save(prefs: list[SalesPreference]) -> None:
    PREFERENCES_PATH.parent.mkdir(parents=True, exist_ok=True)
    PREFERENCES_PATH.write_text(json.dumps([p.model_dump(mode="json") for p in prefs], indent=2) + "\n")


def list_preferences() -> list[SalesPreference]:
    return _load()


def _matches(p: SalesPreference, client: str, conflict_type: str) -> bool:
    return p.client == client and p.conflict_type == conflict_type


def resolve(conflict: Conflict, choice: str, decided_by: str, floor: float | None = None,
            target: float | None = None, now: datetime | None = None) -> tuple[float, float]:
    """Sales decision: validate, mark resolved, store the preference, tell Person A's memory."""
    now = _now(now)
    rng = range_for_choice(conflict, choice, floor, target)   # raises for risk conflicts
    conflict.status = "resolved"
    pref = SalesPreference(
        client=conflict.client, conflict_type=conflict.conflict_type, choice=choice,
        floor=rng[0] if choice == "custom" else None, target=rng[1] if choice == "custom" else None,
        decided_by=decided_by, decided_at=now, notional_at_decision=conflict.notional,
        tenor_at_decision=conflict.tenor, expires_at=now + timedelta(days=PREFERENCE_TTL_DAYS),
    )
    # The newest decision replaces any earlier one for the same client and conflict type.
    prefs = [p for p in _load() if not _matches(p, conflict.client, conflict.conflict_type)]
    _save(prefs + [pref])
    record_sales_decision(conflict.client, conflict.conflict_type, choice)
    audit.log_event("sales_action", conflict.rfq_id, f"sales:{decided_by}",
                    {"action": "resolve", "conflict": conflict, "choice": choice, "range": rng, "preference": pref},
                    f"Sales resolved {conflict.conflict_type} with '{choice}': range {rng[0]:g}-{rng[1]:g} pips",
                    client=conflict.client)
    return rng


def find_preference_with_reason(client: str, conflict_type: str, notional: float, tenor: str,
                                now: datetime | None = None) -> tuple[SalesPreference | None, str]:
    now = _now(now)
    if conflict_type.startswith("risk:"):
        return None, "risk conflicts are never resolved by a stored preference"
    found = [p for p in _load() if _matches(p, client, conflict_type)]
    if not found:
        return None, "no stored preference"
    p = found[-1]
    if p.revoked:
        return None, f"Stored preference not applied: revoked by {p.revoked_by}"
    if now >= p.expires_at:
        return None, f"Stored preference not applied: expired on {p.expires_at.date()}"
    if notional > MATERIALITY_NOTIONAL_FACTOR * p.notional_at_decision:
        return None, (f"Stored preference not applied: notional {notional:g}m is more than "
                      f"{MATERIALITY_NOTIONAL_FACTOR:g}x the {p.notional_at_decision:g}m decided on")
    steps = TENOR_ORDER.index(tenor) - TENOR_ORDER.index(p.tenor_at_decision)
    if steps > MATERIALITY_TENOR_STEPS:
        return None, (f"Stored preference not applied: tenor {tenor} is more than {MATERIALITY_TENOR_STEPS} "
                      f"step beyond the {p.tenor_at_decision} decided on")
    return p, (f"Applied sales preference '{p.choice}' decided by {p.decided_by} on {p.decided_at.date()}")


def find_preference(client: str, conflict_type: str, notional: float, tenor: str,
                    now: datetime | None = None) -> SalesPreference | None:
    return find_preference_with_reason(client, conflict_type, notional, tenor, now)[0]


def mark_applied(pref: SalesPreference) -> None:
    prefs = _load()
    for p in prefs:
        if _matches(p, pref.client, pref.conflict_type) and p.decided_at == pref.decided_at:
            p.times_applied += 1
            pref.times_applied = p.times_applied
    _save(prefs)


def revoke_preference(client: str, conflict_type: str, by: str, now: datetime | None = None) -> bool:
    prefs = _load()
    changed = False
    for p in prefs:
        if _matches(p, client, conflict_type) and not p.revoked:
            p.revoked, p.revoked_by, p.revoked_at = True, by, _now(now)
            changed = True
    _save(prefs)
    if changed:
        audit.log_event("sales_action", None, f"sales:{by}",
                        {"action": "revoke", "client": client, "conflict_type": conflict_type},
                        f"Sales revoked the preference for {conflict_type}", client=client)
    return changed


# --- After a sales decision -----------------------------------------------------------

def resume_after_decision(rfq: RFQ, arbiter_result: ArbiterResult, floor: float, target: float,
                          client_profile: dict, now: datetime | None = None
                          ) -> tuple[ArbiterResult, Negotiation | None]:
    """Re-run the last arbiter checks (four-eyes, auto-quote) with the decided range, then start the
    negotiation. Returns no negotiation when the trader must approve first."""
    from engine.arbiter import continue_with_range
    from engine.negotiation import start
    result = continue_with_range(rfq, arbiter_result, floor, target, client_profile)
    if result.decision.status.value in ("AUTO_QUOTE", "NEGOTIATING"):
        return result, start(rfq, result, client_profile, now=now)
    return result, None
