"""The "provable Chinese wall" demo, from desk/:

    python -m scripts.tamper_demo            # builds a chain, verifies, tampers, verifies again

Live with judges: run the desk, then in MongoDB Atlas (collection desk.audit_chain) let a judge
edit any field of any record, and click Verify in the UI (or run: python -m scripts.tamper_demo --verify).
"""
from __future__ import annotations

import json
import sys

from engine import audit_chain


def show(v: dict) -> None:
    print(("  OK   " if v["ok"] else "  FAIL ") + v["message"] + f"  [{v['storage']}]")


if __name__ == "__main__":
    if "--verify" in sys.argv:
        show(audit_chain.verify())
        print("  revenue:", audit_chain.revenue())
        sys.exit(0)

    audit_chain.reset()
    audit_chain.append("rfq", {"rfq_id": "rfq-1", "client": "brightmoor", "text": "25m EURUSD 3M, buyer"})
    audit_chain.append("constraints", {"rfq_id": "rfq-1", "agents": ["trader", "relationship", "risk"]})
    audit_chain.append("decision", {"rfq_id": "rfq-1", "status": "NEGOTIATING", "margin_pips": 1.5})
    audit_chain.append("deal_won", {"rfq_id": "rfq-1", "client": "brightmoor", "margin_pips": 0.875, "pnl_usd": 2373.44})
    audit_chain.append("decision", {"rfq_id": "rfq-2", "status": "AUTO_QUOTE", "margin_pips": 0.8})
    audit_chain.append("deal_won", {"rfq_id": "rfq-2", "client": "valtera", "margin_pips": 0.8, "pnl_usd": 434.0})
    print("1) Chain written:")
    show(audit_chain.verify())
    print("  revenue:", audit_chain.revenue())

    print("2) Someone quietly edits record 4 (a better price for the bank):")
    if audit_chain.storage() == "local_file":
        lines = audit_chain.LOCAL_FILE.read_text().splitlines()
        rec = json.loads(lines[3])
        rec["payload"]["margin_pips"] = 1.2
        lines[3] = json.dumps(rec)
        audit_chain.LOCAL_FILE.write_text("\n".join(lines) + "\n")
    else:
        audit_chain._mongo().update_one({"seq": 4}, {"$set": {"payload.margin_pips": 1.2}})
    show(audit_chain.verify())
