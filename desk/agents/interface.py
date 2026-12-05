"""Real agent interface: the 5 functions Person B calls. Owner: Person A."""
from __future__ import annotations

from shared.contracts import RFQ, Constraint, Decision, Outcome


def parse_rfq(text: str) -> RFQ:
    # TODO(Person A): parse the client message with llm.chat_json(..., RFQ) + security screen.
    raise NotImplementedError("TODO(Person A): parse_rfq")


def get_constraints(rfq: RFQ) -> list[Constraint]:
    # TODO(Person A): ask trader / relationship / risk agents (private memory) for constraints.
    raise NotImplementedError("TODO(Person A): get_constraints")


def write_reply(rfq: RFQ, decision: Decision) -> str:
    # TODO(Person A): negotiator writes a client-safe message inside the decided range.
    raise NotImplementedError("TODO(Person A): write_reply")


def record_outcome(outcome: Outcome) -> None:
    # TODO(Person A): store the outcome in the agents' memory (learning).
    raise NotImplementedError("TODO(Person A): record_outcome")


def record_sales_decision(client: str, conflict: str, choice: str) -> None:
    # TODO(Person A): remember how sales resolved a conflict for this client.
    raise NotImplementedError("TODO(Person A): record_sales_decision")
