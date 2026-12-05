"""Print three simulated negotiations (fake agents + real arbiter, pricing and negotiation).

    python scripts/simulate_negotiations.py
"""
from __future__ import annotations

import copy
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ["USE_FAKE_AGENTS"] = "true"

from agents import get_constraints  # noqa: E402
from engine import negotiation as N  # noqa: E402
from engine.arbiter import evaluate  # noqa: E402
from shared.config import DATA_DIR  # noqa: E402
from shared.contracts import RFQ  # noqa: E402

T0 = datetime(2026, 12, 5, 10, 0, 0, tzinfo=timezone.utc)
CLIENTS = json.loads((DATA_DIR / "clients.json").read_text())


def row(who, text, intent, neg):
    print(f"  {who:<7} {text[:44]:<44} {intent or '':<14} {neg.current_margin:>5.2f} {neg.breakdown.final_price:>9} {neg.status}")


def run(title, client, messages, trader=None):
    print(f"\n{title}")
    print(f"  {'who':<7} {'message':<44} {'intent':<14} {'pips':>5} {'price':>9} status")
    rfq = RFQ(id=f"sim-{title.split('.')[0]}", client=client, pair="EURUSD", side="buy", notional=25, tenor="3M",
              raw_text="Can you show me 25m EURUSD 3M, I'm a buyer.")
    profile = copy.deepcopy(CLIENTS[client])
    res = evaluate(rfq, get_constraints(rfq), profile)
    print(f"  arbiter: {res.decision.status.value}, range {res.floor}-{res.target} pips (internal)")
    neg = N.start(rfq, res, profile, now=T0)
    row("bank", neg.last_reply, "opening", neg)
    t = 0
    for msg in messages:
        t += 5
        if msg == "<trader approves>":
            neg, reply = N.trader_decision(neg, True, now=T0 + timedelta(seconds=t))
            row("trader", "approves the client's ask", "trader_approved", neg)
        else:
            neg, reply = N.on_client_message(neg, msg, now=T0 + timedelta(seconds=t))
            client_events = [e for e in neg.history if e.who == "client"]
            row("client", msg, client_events[-1].intent, neg)
        if neg.trader_summary and msg != "<trader approves>" and neg.status == "TRADER_APPROVAL":
            print(f"  TRADER  {neg.trader_summary}")
        print(f"  bank    {reply}")
    if neg.feedback_category:
        print(f"  feedback stored: {neg.feedback_category}, {neg.feedback_pips} pips")


N.reset_memory()
run("1. Closes after two 'better' requests", "brightmoor",
    ["That's too wide, can you do better?", "Still too expensive, any room?", "OK, done."])
run("2. Client asks below the floor, trader approves", "brightmoor",
    ["Can you do 0.3 pips better?", "<trader approves>"])
run("3. Client rejects, then answers the feedback question", "valtera",
    ["Pass, not today.", "you were 2 pips off"])
