"""Fake agents with fixed, deterministic values so the engine and UI can be built
without the real agents. Same signatures as interface.py."""
from __future__ import annotations

from shared.contracts import RFQ, Constraint, Decision, Outcome


def parse_rfq(text: str, client: str | None = None) -> RFQ:
    return RFQ(id="rfq-fake-001", client=client or "valtera", pair="EURUSD", side="buy",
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
        relationship = Constraint(agent="relationship", reason=(
            "CONFLICT: 2025-03-10 note says tier 1 strategic with tight pricing, "
            "2026-11-20 note says downgraded to tier 3 after late payment"))
    else:
        relationship = Constraint(agent="relationship", floor=0.4, target=0.6, reason="tier 1 client")
    return [
        trader,
        relationship,
        Constraint(agent="risk", floor=None, target=None, veto=False, reason="within credit limit"),
    ]


def write_reply(rfq: RFQ, decision: Decision) -> str:
    price = f"{decision.price:.5f}" if decision.price is not None else "n/a"
    return f"[fake] {rfq.pair} {rfq.tenor} {rfq.notional:g}m: we can show {price} ({decision.status.value})."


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
