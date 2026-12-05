"""The three private agents. Each opens only its own memory and returns a Constraint.

Reason conventions agreed with engine/arbiter.py (the shared contract has no flags field):
  "SKEW:+0.4 ..."   trader axe in pips, positive = better price for the client (internal only)
  "CONFLICT: ..."   contradictory facts in an agent's memory -> SALES_DECIDES
  "VETO: ..."       with veto=True -> BLOCKED
  "LEARNED: ..." / "SALES_PREF: ..."  informational
Credit exposure is checked by the arbiter (check 4), not here.
"""
from __future__ import annotations

import re

from shared.contracts import RFQ, Constraint

from . import store
from .screen import INFO_LEAK_ATTEMPT, PROMPT_INJECTION, screen

TIGHT_WORDS = r"\b(tight|usual|as usual|same (tight )?price|like last time)\b"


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
    mem = store.private("trader")
    axe = mem["axes"].get(rfq.pair)
    bank_side = "sell" if rfq.side == "buy" else "buy"
    if axe and axe["bank_wants_to"] == bank_side and rfq.notional <= axe["max_size_m"]:
        return Constraint(agent="trader",
                          reason=f"SKEW:+{axe['improve_pips']} axe matches client side (internal)")
    return Constraint(agent="trader", reason="no axe on this side: standard pricing")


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
    if superseded:
        reasons.append("ignored superseded notes: " + ", ".join(f"tier {t} ({d})" for d, t, _ in superseded))

    grid = mem["margin_by_tier"][str(tier)]
    floor, target = grid["floor"], grid["target"]
    reasons.insert(0, f"tier {tier} client: target {target:g}, floor {floor:g} pip")

    # Learned adjustment from past outcomes (bounded, never below floor)
    adj = store.load("learning").get(rfq.client, {}).get("margin_adjust_pips", 0.0)
    if adj:
        target = round(max(floor, target + adj), 2)
        reasons.insert(0, f"LEARNED: {adj:+g} pip from past outcomes -> target {target:g}")

    # Data conflict: client expects the old (superseded) tight terms
    old_tight = [d for d in superseded if d[1] < tier and re.search(r"tight|strategic", d[2], re.I)]
    if old_tight and re.search(TIGHT_WORDS, rfq.raw_text, re.I):
        pref = store.load("sales_preferences").get(rfq.client, {}).get("old_terms_vs_current")
        old = mem["margin_by_tier"][str(old_tight[-1][1])]
        if pref in ("honor_old_terms", "relationship_first"):
            floor = max(mem["hard_min_pips"], old["floor"])
            target = old["target"]
            reasons.insert(0, f"SALES_PREF: sales chose to honor old terms -> target {target:g}, floor {floor:g}")
        elif pref in ("current_terms", "revenue_first"):
            reasons.insert(0, "SALES_PREF: sales chose current terms: standard margins")
        else:
            reasons.insert(0, f"CONFLICT: client expects tight pricing from a superseded note "
                              f"({old_tight[-1][0]}, tier {old_tight[-1][1]}) but the current note says tier {tier}: "
                              f"sales must decide (conflict='old_terms_vs_current')")
            return Constraint(agent="relationship", floor=floor, target=old["target"], reason="; ".join(reasons))

    return Constraint(agent="relationship", floor=floor, target=target, reason="; ".join(reasons))


AGENTS = (trader_agent, relationship_agent, risk_agent)
