"""Check that Person A's agents really reach Cognee Cloud, and load each agent's private memory
into its OWN Cognee dataset (shows the information barrier in the Cognee console).

    cd desk
    python -m scripts.check_cognee          # connect + seed + recall + isolation check
"""
from __future__ import annotations

import asyncio
import json
import traceback

from agents import memory
from agents.store import PRIVATE_DIR, clients
from shared.config import settings


def private_texts() -> dict[str, list[str]]:
    """Each agent's private facts as plain sentences, one dataset per agent."""
    trader = json.loads((PRIVATE_DIR / "trader_private.json").read_text())
    risk = json.loads((PRIVATE_DIR / "risk_private.json").read_text())
    out = {"trader_private": [], "relationship_private": [], "risk_private": []}
    for ccy, m in trader["positions_millions"].items():
        out["trader_private"].append(f"Desk position: {m} million {ccy}.")
    for pair, a in trader["axes"].items():
        out["trader_private"].append(
            f"Axe on {pair}: the desk wants to {a['bank_wants_to']} up to {a['max_size_m']}m and can improve by "
            f"{a['improve_pips']} pip.")
    for cid, c in clients().items():
        for n in c.get("notes", []):
            out["relationship_private"].append(f"Client {c['name']} ({cid}), note dated {n['date']}: {n['text']}")
        out["risk_private"].append(
            f"Client {c['name']} ({cid}): credit limit {c.get('credit_limit')}m, used {c.get('credit_used')}m, "
            f"status {c.get('status')}.")
    out["risk_private"].append("Restricted pairs: " + ", ".join(risk["restricted_pairs"]) + ".")
    return out


async def main() -> None:
    print(f"Cognee URL set: {bool(settings.cognee_service_url)} | API key set: {bool(settings.cognee_api_key)}")
    await memory.connect()
    print("1) connect ............ PASS")

    for dataset, texts in private_texts().items():
        for t in texts:
            await memory.remember(t, dataset)
        print(f"2) remember {dataset:<22} {len(texts)} facts PASS")

    res = await memory.recall("What is the latest note about Quillon's tier?", ["relationship_private"])
    print("3) recall relationship_private:", str(res)[:400])

    res = await memory.recall("What is Quillon's tier?", ["trader_private"])
    print("4) isolation: the trader's dataset asked about client tiers ->", str(res)[:300])
    print("   (expected: nothing about Quillon, the trader never sees client data)")


if __name__ == "__main__":
    try:
        asyncio.run(main())
        print("\nCognee: OK. Open the Cognee console: you should see trader_private, relationship_private, risk_private.")
    except Exception:
        traceback.print_exc()
        print("\nCognee: FAILED. Paste the error above to Claude.")
