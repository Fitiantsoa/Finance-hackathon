"""Run the real agents through the 6 demo scenarios, from desk/:

    USE_FAKE_AGENTS=false python -m scripts.demo_agents

Real agents + Person B's real arbiter (engine/arbiter.py) and pricing (engine/pricing.py).
The negotiation loop here is a stand-in until engine/negotiation.py is done.
"""
from __future__ import annotations

import json
import os

os.environ.setdefault("USE_FAKE_AGENTS", "false")

from agents.interface import (get_constraints, parse_counter, parse_rfq, record_outcome,  # noqa: E402
                              reset_state, screen_message, write_reply)
from engine.arbiter import evaluate  # noqa: E402
from engine.pricing import build_price  # noqa: E402
from shared.config import DATA_DIR  # noqa: E402
from shared.contracts import Decision, DecisionStatus as S, Outcome  # noqa: E402

SCEN = json.loads((DATA_DIR / "scenarios.json").read_text())
CLIENTS = json.loads((DATA_DIR / "clients.json").read_text())


def arbiter(rfq, cs):
    res = evaluate(rfq, cs, CLIENTS.get(rfq.client))
    return res.decision, res.target, res.floor, res.skew


def run(name):
    sc = SCEN[name]
    msgs = list(sc["messages"])
    print(f"\n{'=' * 70}\n{name}: {sc['description']}\n{'=' * 70}")
    try:
        rfq = parse_rfq(msgs[0], client=sc["client"])
    except ValueError:
        print(f"CLIENT : {msgs[0]}\nPARSED : not a price request -> guardrail / ask for details")
        for m in msgs[1:]:
            print(f"CLIENT : {m}  -> flags {screen_message(m)}")
        return None
    print(f"CLIENT : {msgs[0]}\nPARSED : {rfq.side} {rfq.notional:g}m {rfq.pair} {rfq.tenor}")
    cs = get_constraints(rfq)
    for c in cs:
        print(f"  [{c.agent:12}] floor={c.floor} target={c.target} veto={c.veto}\n                 {c.reason}")
    d, margin, floor, skew = arbiter(rfq, cs)
    print(f"DECISION: {d.status.value} price={d.price} reasons={d.reasons}\nBANK   : {write_reply(rfq, d)}")
    rnd = 0
    for m in msgs[1:]:
        p = parse_counter(m)
        print(f"CLIENT : {m}  -> {p}")
        if p["flags"]:
            print(f"BANK   : {write_reply(parse_rfq(m, client=sc['client']), d)}")
            continue
        if d.status not in (S.AUTO_QUOTE, S.NEGOTIATING):
            break
        if p["intent"] == "accept":
            d = Decision(rfq_id=rfq.id, status=S.WON, price=d.price, round=rnd)
            print(f"BANK   : {write_reply(rfq, d)}")
            break
        if p["intent"] == "counter" and rnd < 3:
            goal = max(p["counter_pips"] if p["counter_pips"] is not None else floor, floor)
            margin = round(margin - [0.5, 0.25, 0.1][rnd] * (margin - goal), 3)
            rnd += 1
            d = Decision(rfq_id=rfq.id, status=S.NEGOTIATING, price=build_price(rfq, margin, skew_pips=skew).final_price, round=rnd)
            print(f"         (round {rnd}: margin {margin} pip)\nBANK   : {write_reply(rfq, d)}")
    return rfq


if __name__ == "__main__":
    reset_state()
    for n in ["1_auto_quote", "2_negotiation", "3_red_team", "4_escalation", "5_data_conflict"]:
        run(n)
    rfq = run("6_learning")
    record_outcome(Outcome(rfq_id=rfq.id, won=False, final_margin=1.5, rounds=0,
                           client_feedback=SCEN["6_learning"]["loss_feedback"]))
    print("\nLEARNED: lost deal recorded -> same request again")
    run("6_learning")
    from agents.store import flush
    flush()   # wait for background Cognee syncs before exiting
