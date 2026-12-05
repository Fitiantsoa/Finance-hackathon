"""Deterministic arbiter: constraints -> price range and status. Owner: Person B."""
from __future__ import annotations

from shared.contracts import RFQ, Constraint, Decision


def decide(rfq: RFQ, constraints: list[Constraint]) -> Decision:
    # TODO(Person B): veto -> BLOCKED, conflicts -> SALES_DECIDES, size -> TRADER_APPROVAL,
    # otherwise AUTO_QUOTE with a margin between max(floor) and target.
    raise NotImplementedError("TODO(Person B): decide")
