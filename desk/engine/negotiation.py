"""Negotiation loop between the client and the negotiator. Owner: Person B."""
from __future__ import annotations

from shared.contracts import RFQ, Decision


def handle_message(text: str, client: str) -> dict:
    # TODO(Person B): parse_rfq -> get_constraints -> arbiter.evaluate -> write_reply -> audit.
    # Import agents only through `from agents import ...` (fake or real picked there).
    raise NotImplementedError("TODO(Person B): handle_message")


def next_round(rfq: RFQ, previous: Decision, counter_text: str) -> Decision:
    # TODO(Person B): move inside the arbiter range, never below the floor.
    raise NotImplementedError("TODO(Person B): next_round")
