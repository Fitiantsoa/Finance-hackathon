"""Fake agents with fixed, deterministic values so the engine and UI can be built
without the real agents. Same signatures as interface.py."""
from __future__ import annotations

from shared.contracts import RFQ, Constraint, Decision, Outcome


def parse_rfq(text: str) -> RFQ:
    return RFQ(id="rfq-fake-001", client="valtera", pair="EURUSD", side="buy",
               notional=25.0, tenor="3M", raw_text=text)


def get_constraints(rfq: RFQ) -> list[Constraint]:
    # Conventions the arbiter relies on (to be confirmed by Person A for the real agents):
    #   "SKEW:<signed pips> ..."  trader axe, positive = better price for the client (internal only)
    #   "CONFLICT: ..."           contradictory facts in an agent's memory -> sales decides
    if rfq.side == "buy":
        trader = Constraint(agent="trader", floor=0.3, reason=f"SKEW:+0.4 axed to sell {rfq.pair[:3]}")
    else:
        trader = Constraint(agent="trader", floor=0.3, reason="no axe on this side")
    if rfq.client == "quillon":
        # Format: "CONFLICT: <subject> <fact> (note <date>) vs <fact> (note <date>)"
        relationship = Constraint(agent="relationship",
                                  reason="CONFLICT: tier tier1 (note 2025-03-10) vs tier3 (note 2026-11-20)")
    else:
        relationship = Constraint(agent="relationship", floor=0.4, target=0.6, reason="tier 1 client")
    return [
        trader,
        relationship,
        Constraint(agent="risk", floor=None, target=None, veto=False, reason="within credit limit"),
    ]


def write_reply(rfq: RFQ, decision: Decision) -> str:
    # decision.reasons carries only public reply hints from the engine (engine.negotiation.PUBLIC_HINTS).
    hints = set(decision.reasons)
    price = f"{decision.price:.5f}".rstrip("0") if decision.price is not None else "n/a"
    if "feedback_request" in hints:
        return "Thanks for the request. If you can share, were we close?"
    if "feedback_thanks" in hints:
        return "[fake] Thanks a lot for the feedback."
    if "checking" in hints:
        return "[fake] Let me check with the desk, one moment."
    if decision.status.value == "WON":
        verb = "buy" if rfq.side == "buy" else "sell"
        return f"[fake] Done: you {verb} {rfq.notional:g}m {rfq.pair} {rfq.tenor} at {price}."
    if decision.status.value == "LOST":
        return "[fake] Understood, thanks for the request."
    text = f"[fake] {rfq.pair} {rfq.tenor} {rfq.notional:g}m: we can show {price} ({decision.status.value})"
    if "price_refreshed" in hints:
        text += ", price refreshed"
    if "clarify" in hints:
        text += ". Sorry, could you clarify what you need?"
    if "best_price" in hints:
        text += ". This is our best price"
    return text + "."


def record_outcome(outcome: Outcome) -> None:
    return None


def record_sales_decision(client: str, conflict: str, choice: str) -> None:
    return None
