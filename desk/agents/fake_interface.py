"""Fake agents with fixed, deterministic values so the engine and UI can be built
without the real agents. Same signatures as interface.py."""
from __future__ import annotations

import re

from shared.contracts import RFQ, Constraint, Decision, Outcome


_CCY = r"(EUR|GBP|USD|JPY|CHF|AUD|CAD|RUB|IRR|KPW)"
_NICKNAMES = {"cable": "GBPUSD", "fiber": "EURUSD", "yen": "USDJPY"}
_TENOR_WORDS = [(r"\bspot\b", "SPOT"), (r"\b1\s*w(ee)?k?\b", "1W"), (r"\b(1|one)\s*months?\b", "1M"),
                (r"\b(3|three)\s*months?\b", "3M"), (r"\b(1|one)\s*y(ea)?r?\b", "1Y"),
                (r"\b1w\b", "1W"), (r"\b1m\b", "1M"), (r"\b3m\b", "3M")]


def parse_rfq(text: str, client: str | None = None) -> RFQ:
    """Regex stand-in for Person A's parser. The engine sets the real id and client.
    Raises ValueError when the message is not a price request (no pair or no amount)."""
    t = text.lower()
    m = re.search(rf"\b{_CCY}\s*/?\s*{_CCY}\b", text.upper())
    pair = m.group(1) + m.group(2) if m else next((v for k, v in _NICKNAMES.items() if k in t), None)
    amount = re.search(r"(\d+(?:\.\d+)?)\s*(m|mm|mio|million)\b", t)
    if not pair or not amount:
        raise ValueError("not a price request: need an amount and a currency pair")
    rest = t[:amount.start()] + " " + t[amount.end():]          # "25m" must not be read as the tenor 1M
    tenor = next((v for pat, v in _TENOR_WORDS if re.search(pat, rest)), "SPOT")
    side = "sell" if re.search(r"\b(sell|seller|selling)\b", t) else "buy"
    return RFQ(id="rfq-fake", client=client or "unknown", pair=pair, side=side, notional=float(amount.group(1)),
               tenor=tenor, raw_text=text)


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


# Extras (same names as interface.py)
from .screen import parse_counter, screen as screen_message  # noqa: E402,F401


def reset_state() -> None:
    return None


def deal_room(rfq_id: str | None = None) -> list:
    return []
