"""Create one RFQ and print what the fake agents return for it.

    python scripts/show_fake_constraints.py              # client valtera
    python scripts/show_fake_constraints.py quillon      # any client from data/clients.json
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ["USE_FAKE_AGENTS"] = "true"  # this script is about the fakes, whatever .env says

from agents import get_constraints  # noqa: E402  (the single import point)
from shared.contracts import RFQ  # noqa: E402

client = sys.argv[1] if len(sys.argv) > 1 else "valtera"
rfq = RFQ(id="rfq-demo-001", client=client, pair="EURUSD", side="buy", notional=25.0,
          tenor="3M", raw_text="Can you show me 25m EURUSD 3M, I'm a buyer.")

print(f"RFQ {rfq.id}: {rfq.client} {rfq.side}s {rfq.notional:g}m {rfq.pair} {rfq.tenor}")
for c in get_constraints(rfq):
    print(f"  {c.agent:<12} floor={c.floor}  target={c.target}  veto={c.veto}  ({c.reason})")
