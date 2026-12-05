"""The four private agents. Each one:
  - opens ONLY its own AgentMemory,
  - may read the PUBLIC deal room (constraints published before it),
  - returns a Constraint, never raw private data.

The numbers are decided by code. (Optional: ask Gemini to word the `reason`.)
"""
from __future__ import annotations

import json

from contracts import RFQ, Constraint
from . import config
from .facts import resolve_facts
from .memory import AgentMemory, publish_to_deal_room


def _market() -> dict:
    return json.loads((config.MOCK_DIR / "market.json").read_text())


def _bank_side(rfq: RFQ) -> str:
    return "sell" if rfq.side == "buy" else "buy"


# ------------------------------------------------------------------ risk
def risk_agent(rfq: RFQ) -> Constraint:
    mem = AgentMemory("risk_private").load()
    credit = mem["credit_lines_millions"].get(rfq.client, 0)
    auto_limit = mem["auto_quote_limit_millions"].get(rfq.client, 0)
    c = Constraint(agent="risk", max_notional=credit, max_auto_notional=auto_limit)

    vetoes = []
    if rfq.pair in mem.get("restricted_pairs", []):
        vetoes.append("Instrument on restricted list")
        c.flags.append("RESTRICTED")
    if rfq.notional > credit:
        vetoes.append(f"Credit exceeded: OK up to {credit:g}m")
    if rfq.client in mem.get("alerts", {}):
        vetoes.append("Open compliance alert on this client")
    if vetoes:
        c.veto, c.reason = True, "VETO: " + "; ".join(vetoes)
    else:
        c.reason = f"OK up to {credit:g}m; auto-quote up to {auto_limit:g}m"
    return c


# ------------------------------------------------------------------ trader
def trader_agent(rfq: RFQ) -> Constraint:
    mem = AgentMemory("trader_private").load()
    c = Constraint(agent="trader")

    if rfq.pair in mem.get("restricted", []):
        c.veto, c.reason, c.flags = True, "Trader will not price this instrument", ["RESTRICTED"]
        return c

    axe = mem.get("axes", {}).get(rfq.pair)
    if axe and axe["direction"] == _bank_side(rfq) and rfq.notional <= axe.get("max_size", 0):
        c.floor = axe.get("min_margin_with_axe_pips", 0.2)
        c.flags.append("AXE_MATCH")
        c.reason = f"Can improve the price by {axe['improve_pips']} pip on this side"
    else:
        c.reason = "No axe on this side: standard pricing"

    if _market().get("regime") == "high_vol":
        c.flags.append("HIGH_VOLATILITY")
        c.reason += "; volatile market, trader wants to approve"
    return c


# ------------------------------------------------------------------ relationship
def relationship_agent(rfq: RFQ) -> Constraint:
    mem = AgentMemory("relationship_private").load()
    res = resolve_facts(mem.get("facts", []), rfq.client)
    cur = res["current"]
    c = Constraint(agent="relationship")
    reasons = []

    if not cur and not res["conflicting"]:
        c.flags.append("NEW_CLIENT")
        reasons.append("New client: no history")

    tier = cur.get("tier")
    if tier is not None:
        c.flags.append(f"TIER_{tier}")
    if cur.get("min_margin_pips") is not None:
        c.floor = cur["min_margin_pips"]
    if cur.get("strategic"):
        reasons.append(f"Strategic client: minimum margin {c.floor or 0:g} pip")
        if cur.get("desired_margin_pips") is not None:
            c.target = cur["desired_margin_pips"]
            reasons.append(f"wants a tight quote around {c.target:g} pip")

    if res["superseded"]:
        c.flags.append("SUPERSEDED_FACT_IGNORED")
        old = ", ".join(f"{f['key']}={f['value']} ({f['date']})" for f in res["superseded"])
        reasons.append(f"ignored superseded facts: {old}")
    if res["conflicting"]:
        c.flags.append("CONFLICTING_DATA")
        conf = "; ".join(f"{x['key']} is {x['values']} on {x['date']}" for x in res["conflicting"])
        reasons.append(f"CONFLICT in client data, human must check: {conf}")

    c.reason = "; ".join(reasons) or "Known client, no special terms"
    return c


# ------------------------------------------------------------------ revenue
def revenue_agent(rfq: RFQ, published: list[Constraint]) -> Constraint:
    """Reads its own targets + learned adjustments, and the PUBLIC constraints already published."""
    mem = AgentMemory("revenue_private").load()
    hard_min = mem.get("hard_min_pips", 0.3)

    rel = next((p for p in published if p.agent == "relationship"), None)
    tier = next((f.split("_")[1] for f in (rel.flags if rel else []) if f.startswith("TIER_")), None)
    grid = mem["by_tier"].get(tier, mem["default"]) if tier else mem["default"]
    target, floor = grid["target_pips"], grid["floor_pips"]
    c = Constraint(agent="revenue")
    reasons = [f"Target margin {target:g} pip, floor {floor:g} pip"]

    # Self-improvement: learned per-client adjustment (bounded)
    adj = mem.get("learned", {}).get(rfq.client, {}).get("margin_adjust_pips", 0.0)
    if adj:
        target = round(max(floor, target + adj), 2)
        c.flags.append("LEARNED_ADJUSTMENT")
        reasons.append(f"learned adjustment {adj:+g} pip from past outcomes -> target {target:g}")

    # Conflict resolution learned from the salesperson
    pref = mem.get("sales_preferences", {}).get(rfq.client, {}).get("revenue_vs_relationship")
    if pref == "relationship_first" and rel and rel.target is not None:
        target = rel.target
        floor = max(hard_min, rel.floor if rel.floor is not None else hard_min)
        c.flags.append("SALES_PREFERENCE_APPLIED")
        reasons.append(f"sales chose relationship first for this client -> target {target:g}, floor {floor:g}")
    elif pref == "revenue_first":
        c.flags.append("SALES_PREFERENCE_APPLIED")
        reasons.append("sales chose revenue first for this client")

    c.target, c.floor = target, floor
    c.reason = "; ".join(reasons)
    return c


# ------------------------------------------------------------------ public entry point
def get_constraints(rfq: RFQ) -> list[Constraint]:
    """Run all private agents in order and publish their constraints to the deal room."""
    out: list[Constraint] = [risk_agent(rfq), trader_agent(rfq), relationship_agent(rfq)]
    out.append(revenue_agent(rfq, out))

    # Cross-agent conflict detection (Person B still decides what to do with it).
    rel = next(c for c in out if c.agent == "relationship")
    rev = next(c for c in out if c.agent == "revenue")
    if rel.target is not None and rev.floor is not None and rel.target < rev.floor:
        for c in (rel, rev):
            c.flags.append("AGENT_CONFLICT")
        rev.reason += f"; CONFLICT: relationship wants {rel.target:g} but revenue floor is {rev.floor:g}"

    for c in out:
        publish_to_deal_room({"rfq_id": rfq.id, "client": rfq.client, **c.to_dict()})
    return out
