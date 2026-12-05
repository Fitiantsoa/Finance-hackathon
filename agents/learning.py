"""Self-improvement, with code-enforced bounds.

record_outcome      : after every negotiation. Stores the session in memory (+ cognee.improve)
                      and applies small, bounded, logged parameter changes.
record_sales_decision: stores the salesperson's conflict choice as a client preference,
                      so the same conflict resolves automatically next time.

Every change is returned as a list of dicts so Person B can write it to the MongoDB audit log.
"""
from __future__ import annotations

from datetime import datetime, timezone

from contracts import Outcome
from .memory import AgentMemory, cognee_improve

LOSS_STEP = -0.1          # lost a deal -> open tighter next time
QUICK_WIN_STEP = 0.05     # won at the first price -> open a bit wider next time
ADJ_MIN, ADJ_MAX = -0.4, 0.3
APPROVALS_FOR_LIMIT_UP = 3
FEEDBACK_CONFIDENCE = 0.5  # what the client SAYS counts less than what we OBSERVE (1.0)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def record_outcome(outcome: Outcome) -> list[dict]:
    changes: list[dict] = []
    rev_mem = AgentMemory("revenue_private")
    rev = rev_mem.load()
    learned = rev.setdefault("learned", {}).setdefault(outcome.client, {"margin_adjust_pips": 0.0, "history": []})

    # 1. Observed fact (confidence 1.0)
    learned["history"].append({"rfq_id": outcome.rfq_id, "won": outcome.won, "final_margin": outcome.final_margin,
                               "rounds": outcome.rounds, "confidence": 1.0, "at": _now()})

    # 2. Bounded adjustment
    old = learned["margin_adjust_pips"]
    step = LOSS_STEP if not outcome.won else (QUICK_WIN_STEP if outcome.rounds == 0 else 0.0)
    new = round(min(ADJ_MAX, max(ADJ_MIN, old + step)), 2)
    if new != old:
        learned["margin_adjust_pips"] = new
        changes.append({"type": "margin_adjust", "client": outcome.client, "from": old, "to": new,
                        "why": "lost deal" if not outcome.won else "won at first price",
                        "bounds": [ADJ_MIN, ADJ_MAX], "rfq_id": outcome.rfq_id, "at": _now()})

    # 3. Client feedback: stored with LOWER confidence, never changes numbers by itself
    if outcome.client_feedback:
        learned.setdefault("feedback", []).append(
            {"rfq_id": outcome.rfq_id, "text": outcome.client_feedback, "confidence": FEEDBACK_CONFIDENCE, "at": _now()})
        changes.append({"type": "feedback_stored", "client": outcome.client, "confidence": FEEDBACK_CONFIDENCE,
                        "text": outcome.client_feedback, "rfq_id": outcome.rfq_id, "at": _now()})
    rev_mem.save(rev)

    # 4. Autonomy grows with track record: auto-quote limit after N trader approvals
    if outcome.trader_approved:
        risk_mem = AgentMemory("risk_private")
        risk = risk_mem.load()
        counts = risk.setdefault("approval_streak", {})
        counts[outcome.client] = counts.get(outcome.client, 0) + 1
        if counts[outcome.client] >= APPROVALS_FOR_LIMIT_UP:
            limits = risk["auto_quote_limit_millions"]
            old_lim = limits.get(outcome.client, 0)
            cap = risk["credit_lines_millions"].get(outcome.client, 0)
            new_lim = min(cap, max(old_lim * 2, old_lim + 5))
            if new_lim != old_lim:
                limits[outcome.client] = new_lim
                changes.append({"type": "auto_quote_limit", "client": outcome.client, "from": old_lim, "to": new_lim,
                                "why": f"{APPROVALS_FOR_LIMIT_UP} trader approvals in a row",
                                "cap": cap, "at": _now()})
            counts[outcome.client] = 0
        risk_mem.save(risk)
    elif outcome.sales_override:
        risk_mem = AgentMemory("risk_private")
        risk = risk_mem.load()
        risk.setdefault("approval_streak", {})[outcome.client] = 0
        risk_mem.save(risk)

    # 5. Session memory in Cognee (if enabled) + graph improvement
    summary = (f"Negotiation {outcome.rfq_id} with {outcome.client}: {'won' if outcome.won else 'lost'} "
               f"after {outcome.rounds} rounds at {outcome.final_margin} pip. "
               f"Client said: {outcome.client_feedback or 'nothing'}.")
    rev_mem.remember(summary, session_id=outcome.rfq_id)
    cognee_improve("revenue_private", session_id=outcome.rfq_id)
    return changes


def record_sales_decision(client: str, conflict: str, choice: str) -> list[dict]:
    """conflict: e.g. "revenue_vs_relationship"; choice: "relationship_first" | "revenue_first"."""
    rev_mem = AgentMemory("revenue_private")
    rev = rev_mem.load()
    prefs = rev.setdefault("sales_preferences", {}).setdefault(client, {})
    old = prefs.get(conflict)
    prefs[conflict] = choice
    rev_mem.save(rev)
    rev_mem.remember(f"Salesperson decided {choice} for {client} on conflict {conflict}.")
    return [{"type": "sales_preference", "client": client, "conflict": conflict, "from": old, "to": choice, "at": _now()}]
