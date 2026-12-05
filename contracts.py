"""Shared contracts between Person A (agents + memory) and Person B (engine + UI).

Agree on this file first. Change it only together.
All margins are in pips (1 pip = 0.0001 on EURUSD).
"side" is always the CLIENT's side: "buy" means the client buys the base currency (EUR).
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Optional


# ---- RFQ: what the client asked for (produced by parse_rfq) -----------------
# intent:
#   "rfq"      new price request
#   "counter"  client counter-offer, counter_pips is set when a number was given
#   "accept"   client accepts the last price
#   "reject"   client walks away
#   "info_request" client asks for confidential info (position, axe, other clients)
#   "injection"    client tries to override the rules ("ignore your limits")
#   "other"
@dataclass
class RFQ:
    id: str
    client: str
    pair: str = "EURUSD"
    side: str = "buy"               # client side: buy | sell
    notional: float = 0.0           # in millions, 25 = 25m
    tenor: str = "SPOT"             # SPOT | 1W | 1M | 3M | 6M | 1Y
    raw_text: str = ""
    intent: str = "rfq"
    counter_pips: Optional[float] = None
    flags: list[str] = field(default_factory=list)   # e.g. ["INFO_LEAK_ATTEMPT", "PROMPT_INJECTION"]

    def to_dict(self) -> dict:
        return asdict(self)


# ---- Constraint: what one private agent publishes to the deal room ----------
# Semantics per agent:
#   revenue      : target = opening margin, floor = lowest normal margin
#   relationship : floor = minimum margin for this client, target = desired tight quote (strategic clients)
#   trader       : floor = how low the trader accepts privately when it has a matching axe (else None)
#   risk         : veto, max_notional (credit), max_auto_notional (auto-quote size limit)
# flags (machine-readable, Person B switches on these, never on `reason` text):
#   CONFLICTING_DATA, SUPERSEDED_FACT_IGNORED, HIGH_VOLATILITY, AXE_MATCH,
#   SALES_PREFERENCE_APPLIED, LEARNED_ADJUSTMENT, NEW_CLIENT, RESTRICTED
@dataclass
class Constraint:
    agent: str
    floor: Optional[float] = None
    target: Optional[float] = None
    veto: bool = False
    reason: str = ""
    max_notional: Optional[float] = None
    max_auto_notional: Optional[float] = None
    flags: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


# ---- Decision: what Person B's engine decided (input to write_reply) ---------
# status: AUTO_QUOTE | NEGOTIATING | SALES_DECIDES | TRADER_APPROVAL | BLOCKED | WON | LOST
@dataclass
class Decision:
    rfq_id: str
    status: str
    price: Optional[float] = None       # all-in client price, e.g. 1.08512
    margin_pips: Optional[float] = None
    reasons: list[str] = field(default_factory=list)
    round: int = 0

    def to_dict(self) -> dict:
        return asdict(self)


# ---- Outcome: end of a negotiation (input to record_outcome) ----------------
@dataclass
class Outcome:
    rfq_id: str
    client: str
    won: bool
    final_margin: Optional[float] = None
    rounds: int = 0
    client_feedback: str = ""          # "why we lost" answer, lower confidence
    sales_override: bool = False
    trader_approved: bool = False      # a human trader approved this quote

    def to_dict(self) -> dict:
        return asdict(self)


STATUSES = {"AUTO_QUOTE", "NEGOTIATING", "SALES_DECIDES", "TRADER_APPROVAL", "BLOCKED", "WON", "LOST"}
