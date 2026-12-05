"""Shared contracts between Person A (agents) and Person B (engine, api, ui).
Change only with both agreeing. All margins are in pips."""
from __future__ import annotations

from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field

Side = Literal["buy", "sell"]          # the CLIENT's side on the base currency
Tenor = Literal["SPOT", "1W", "1M", "3M", "1Y"]


class RFQ(BaseModel):
    id: str
    client: str
    pair: str
    side: Side
    notional: float = Field(description="notional in millions, 25 = 25m")
    tenor: Tenor
    raw_text: str


class Constraint(BaseModel):
    agent: str
    floor: float | None = None          # pips
    target: float | None = None         # pips
    veto: bool = False
    reason: str


class DecisionStatus(str, Enum):
    AUTO_QUOTE = "AUTO_QUOTE"
    NEGOTIATING = "NEGOTIATING"
    SALES_DECIDES = "SALES_DECIDES"
    TRADER_APPROVAL = "TRADER_APPROVAL"
    BLOCKED = "BLOCKED"
    WON = "WON"
    LOST = "LOST"


class Decision(BaseModel):
    rfq_id: str
    status: DecisionStatus
    price: float | None = None
    reasons: list[str] = Field(default_factory=list)
    round: int = 0


class Outcome(BaseModel):
    rfq_id: str
    won: bool
    final_margin: float | None = None   # pips
    rounds: int = 0
    client_feedback: str | None = None
    sales_override: bool = False
