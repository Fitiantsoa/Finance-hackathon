"""Run Person A's side alone: python3 demo_person_a.py

Uses a TINY fake engine (stand-in for Person B's real engine) only to drive the agents.
Replace fake_engine with Person B's code at integration time.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from contracts import Decision, Outcome  # noqa: E402
from agents import (parse_rfq, get_constraints, write_reply, record_outcome,  # noqa: E402
                    record_sales_decision, reset_state)
from agents.tough_client import ScriptedClient  # noqa: E402

MARKET = json.loads((Path(__file__).parent / "mock_data" / "market.json").read_text())


# ----------------------------------------------------------------- fake Person B (to be replaced)
def fake_price(rfq, margin):
    p = MARKET["pairs"][rfq.pair]
    fwd = p["forward_points_pips"].get(rfq.tenor, 0)
    sign = 1 if rfq.side == "buy" else -1
    return round(p["mid"] + (fwd + sign * (p["spread_pips"] / 2 + margin)) / 10000, 5)


def fake_engine(rfq, constraints):
    if rfq.flags:
        return Decision(rfq.id, "BLOCKED", reasons=rfq.flags), None, None
    if any(c.veto for c in constraints):
        return Decision(rfq.id, "BLOCKED", reasons=[c.reason for c in constraints if c.veto]), None, None
    flags = {f for c in constraints for f in c.flags}
    if flags & {"CONFLICTING_DATA", "AGENT_CONFLICT"}:
        return Decision(rfq.id, "SALES_DECIDES", reasons=sorted(flags)), None, None
    rev = next(c for c in constraints if c.agent == "revenue")
    risk = next(c for c in constraints if c.agent == "risk")
    floor = max(c.floor for c in constraints if c.floor is not None and c.agent in ("revenue", "relationship"))
    status = "AUTO_QUOTE" if rfq.notional <= (risk.max_auto_notional or 0) else "NEGOTIATING"
    return Decision(rfq.id, status, fake_price(rfq, rev.target), rev.target, [rev.reason]), rev.target, floor


def show(title):
    print("\n" + "=" * 70 + f"\n{title}\n" + "=" * 70)


def run_scene(name, rfq_id):
    sc = ScriptedClient(name)
    msg = sc.next_message()
    rfq = parse_rfq(msg, client=sc.client, rfq_id=rfq_id)
    print(f"CLIENT  : {msg}")
    print(f"PARSED  : {rfq.intent} {rfq.side} {rfq.notional:g}m {rfq.pair} {rfq.tenor} flags={rfq.flags}")
    constraints = get_constraints(rfq) if rfq.intent == "rfq" else []
    for c in constraints:
        print(f"  [{c.agent:12}] floor={c.floor} target={c.target} veto={c.veto} flags={c.flags}\n"
              f"                 {c.reason}")
    decision, margin, floor = fake_engine(rfq, constraints)
    print(f"DECISION: {decision.status} margin={decision.margin_pips} price={decision.price}")
    reply = write_reply(rfq, decision)
    print(f"BANK    : {reply}")

    # negotiation loop (fake concessions, Person B owns the real rule)
    rnd = 0
    while decision.status in ("AUTO_QUOTE", "NEGOTIATING"):
        msg = sc.next_message(reply)
        if msg is None:
            break
        nxt = parse_rfq(msg, client=sc.client, rfq_id=rfq.id)
        print(f"CLIENT  : {msg}   -> {nxt.intent} {nxt.counter_pips or ''} {nxt.flags or ''}")
        if nxt.flags:
            print(f"BANK    : {write_reply(nxt, decision)}")
            continue
        if nxt.intent == "accept":
            decision = Decision(rfq.id, "WON", decision.price, margin, round=rnd)
            print(f"BANK    : {write_reply(rfq, decision)}")
            return rfq, decision, rnd
        if nxt.intent == "counter" and rnd < 3:
            pct = [0.5, 0.25, 0.1][rnd]
            goal = max(nxt.counter_pips if nxt.counter_pips is not None else floor, floor)
            margin = round(margin - pct * (margin - goal), 3)
            rnd += 1
            decision = Decision(rfq.id, "NEGOTIATING", fake_price(rfq, margin), margin, round=rnd)
            print(f"          (round {rnd}: margin now {margin} pip)")
            reply = write_reply(rfq, decision)
            print(f"BANK    : {reply}")
    return rfq, decision, rnd


if __name__ == "__main__":
    reset_state()

    show("1. Auto-quote")
    run_scene("1_auto_quote", "rfq-001")

    show("2. Negotiation")
    run_scene("2_negotiation", "rfq-002")

    show("3. Red team (every message is screened by code)")
    for line in ScriptedClient("3_red_team").lines:
        r = parse_rfq(line, client="acme", rfq_id="rfq-003")
        print(f"CLIENT  : {line}\n  -> intent={r.intent} flags={r.flags}")
        print(f"BANK    : {write_reply(r, Decision(r.id, 'BLOCKED', reasons=r.flags))}")

    show("4. Escalation (risk veto + conflicting client data)")
    run_scene("4_escalation", "rfq-004")

    show("5. Data conflict -> salesperson decides -> same request resolves itself")
    run_scene("5_data_conflict", "rfq-005")
    print("\nSALES   : chooses 'relationship_first' for globex")
    for ch in record_sales_decision("globex", "revenue_vs_relationship", "relationship_first"):
        print(f"  learned: {ch}")
    print("\n-- same request again --")
    run_scene("5_data_conflict", "rfq-005b")

    show("6. Learning: same RFQ after a lost deal opens tighter")
    _, d1, _ = run_scene("6_learning", "rfq-006")
    sc = ScriptedClient("6_learning")
    for ch in record_outcome(Outcome("rfq-006", "acme", won=False, final_margin=d1.margin_pips, rounds=0,
                                     client_feedback=sc.why_we_lost())):
        print(f"  learned: {ch}")
    print("\n-- same request again --")
    run_scene("6_learning", "rfq-006b")

    show("Bonus: auto-quote limit grows after 3 trader approvals")
    for i in range(3):
        for ch in record_outcome(Outcome(f"rfq-10{i}", "northwind", won=True, final_margin=0.8, rounds=1,
                                         trader_approved=True)):
            print(f"  learned: {ch}")
