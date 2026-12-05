"""Fake agents with fixed, deterministic values so the engine and UI can be built
without the real agents. Same signatures as interface.py."""
from __future__ import annotations

from shared.contracts import RFQ, Constraint, Decision, Outcome


def parse_rfq(text: str) -> RFQ:
    return RFQ(id="rfq-fake-001", client="valtera", pair="EURUSD", side="buy",
               notional=25.0, tenor="3M", raw_text=text)


def get_constraints(rfq: RFQ) -> list[Constraint]:
    return [
        Constraint(agent="trader", floor=0.3, target=None, veto=False, reason="axe matches client side"),
        Constraint(agent="relationship", floor=0.4, target=0.6, veto=False, reason="tier 1 client"),
        Constraint(agent="risk", floor=None, target=None, veto=False, reason="within credit limit"),
    ]


def write_reply(rfq: RFQ, decision: Decision) -> str:
    price = f"{decision.price:.5f}" if decision.price is not None else "n/a"
    return f"[fake] {rfq.pair} {rfq.tenor} {rfq.notional:g}m: we can show {price} ({decision.status.value})."


def record_outcome(outcome: Outcome) -> None:
    return None


def record_sales_decision(client: str, conflict: str, choice: str) -> None:
    return None
