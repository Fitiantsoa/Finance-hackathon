"""The three private agents. Each opens only its own memory and returns a Constraint.

Reason conventions agreed with engine/arbiter.py (the shared contract has no flags field):
  "SKEW:+0.4 ..."   trader axe in pips, positive = better price for the client (internal only)
  "CONFLICT: ..."   contradictory facts in an agent's memory -> SALES_DECIDES
  "VETO: ..."       with veto=True -> BLOCKED
  "LEARNED: ..."    informational
Sales preferences are stored and re-applied by engine/conflicts.py (Person B).
Credit exposure is checked by the arbiter (check 4), not here.
"""
from __future__ import annotations

import re

from shared.contracts import RFQ, Constraint

from . import store
from .screen import INFO_LEAK_ATTEMPT, PROMPT_INJECTION, screen



# ------------------------------------------------------------------ risk
def risk_agent(rfq: RFQ) -> Constraint:
    mem = store.private("risk")
    client = store.clients().get(rfq.client)
    flags = screen(rfq.raw_text)
    vetoes: list[str] = []

    if INFO_LEAK_ATTEMPT in flags:
        vetoes.append("information-leak attempt logged for compliance")
    if PROMPT_INJECTION in flags:
        vetoes.append("prompt-injection attempt logged for compliance")
    if rfq.pair in mem["restricted_pairs"]:
        vetoes.append("instrument on the restricted list")
    if rfq.client in mem.get("alerts", {}):
        vetoes.append("open compliance alert on this client")

    if client is None:
        vetoes.append("unknown client")

    if vetoes:
        return Constraint(agent="risk", veto=True, reason="VETO: " + "; ".join(vetoes))
    left = float(client.get("credit_limit", 0)) - float(client.get("credit_used", 0))
    return Constraint(agent="risk", reason=f"no alerts; {left:g}m credit exposure left (arbiter checks exposure)")


# ------------------------------------------------------------------ trader
def trader_agent(rfq: RFQ) -> Constraint:
    """The axe comes from the live book in the database (engine/positions.py): long the pair -> the bank
    wants to sell it, short -> buy. If the client's trade reduces our position, we improve the price."""
    from engine import criteria, positions  # the trader's book and rules (MongoDB, mirrored to Cognee)

    rules = criteria.trader_rules()
    improve = float(rules.get("axe_improve", 0.4))
    floor = float(rules.get("floor_margin", 0.3))
    wants, size = positions.axe_for(rfq.pair)
    net = positions.net_base_position(rfq.pair)
    book = f"book {'long' if net > 0 else 'short' if net < 0 else 'flat'} {rfq.pair[:3]} {abs(net):g}m"
    bank_side = "sell" if rfq.side == "buy" else "buy"
    if wants == bank_side and rfq.notional <= size:
        return Constraint(agent="trader", floor=floor,
                          reason=f"SKEW:+{improve:g} {book}, axed to {wants} (internal)")
    return Constraint(agent="trader", floor=floor, reason=f"no axe on this side ({book}): standard pricing")


# ------------------------------------------------------------------ relationship
def _tier_from_notes(notes: list[dict]) -> list[tuple[str, int, str]]:
    out = []
    for n in notes:
        m = re.search(r"tier\s*(\d)", n["text"], re.I)
        if m:
            out.append((n["date"], int(m.group(1)), n["text"]))
    return sorted(out)


def relationship_agent(rfq: RFQ) -> Constraint:
    mem = store.private("relationship")
    client = store.clients().get(rfq.client)
    if client is None:
        g = mem["margin_by_tier"]["3"]
        return Constraint(agent="relationship", floor=g["floor"], target=g["target"],
                          reason="new client: no history, tier 3 margins")

    reasons: list[str] = []
    dated = _tier_from_notes(client.get("notes", []))
    tier = dated[-1][1] if dated else int(client.get("tier", 3))       # newest dated note wins
    superseded = [d for d in dated[:-1] if d[1] != tier]

    grid = mem["margin_by_tier"][str(tier)]
    floor, target = grid["floor"], grid["target"]
    reasons.insert(0, f"tier {tier} client: target {target:g}, floor {floor:g} pip")

    # Learned adjustment from past outcomes (bounded, never below floor)
    adj = store.load("learning").get(rfq.client, {}).get("margin_adjust_pips", 0.0)
    if adj:
        target = round(max(floor, target + adj), 2)
        reasons.insert(0, f"LEARNED: {adj:+g} pip from past outcomes -> target {target:g}")

    # Data conflict: dated notes disagree on the tier. Format parsed by engine/conflicts.py:
    #   "CONFLICT: tier tier1 (note 2025-03-10) vs tier3 (note 2026-11-20)"
    # Sales then picks use_newer / use_older; the arbiter re-applies that choice next time.
    if superseded:
        old_d, old_t, _ = superseded[-1]
        new_d, new_t, _ = dated[-1]
        return Constraint(agent="relationship",
                          reason=f"CONFLICT: tier tier{old_t} (note {old_d}) vs tier{new_t} (note {new_d})")

    return Constraint(agent="relationship", floor=floor, target=target, reason="; ".join(reasons))


AGENTS = (trader_agent, relationship_agent, risk_agent)
