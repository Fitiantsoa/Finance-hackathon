"""Smoke tests. Run from desk/:  python scripts/check_setup.py
Every check prints PASS or FAIL; a failure never stops the next checks."""
from __future__ import annotations

import asyncio
import os
import sys
import traceback
import uuid
from pathlib import Path
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from shared.config import REQUIRED_ENV, settings  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(name: str, fn: Callable[[], str | None]) -> None:
    try:
        detail = fn()
        print(f"PASS  {name}" + (f"  ({detail})" if detail else ""))
        RESULTS.append((name, True))
    except Exception as exc:  # report and keep going
        print(f"FAIL  {name}: {type(exc).__name__}: {exc}")
        if os.getenv("CHECK_VERBOSE"):
            traceback.print_exc()
        RESULTS.append((name, False))


def check_env() -> str:
    missing = [k for k in REQUIRED_ENV if not os.getenv(k)]
    if missing:
        raise RuntimeError(f"missing in .env: {', '.join(missing)}")
    return "all set (values not shown)"


def check_ollama() -> str:
    from agents.llm import chat

    answer = chat("Reply with the single word: ready")
    if not answer:
        raise RuntimeError("empty answer")
    return f"{settings.gemma_model} said: {answer[:40]!r}"


def check_chat_json() -> str:
    from agents.llm import chat_json
    from shared.contracts import RFQ

    text = "can you show me 25m EURUSD 3M, I'm a buyer"
    rfq = chat_json(
        f"Extract the FX request as an RFQ. Use id 'rfq-check', client 'setup', raw_text exactly the "
        f"message, notional in millions.\nMessage: {text}",
        RFQ,
    )
    if (rfq.pair, rfq.side, rfq.tenor, rfq.notional) != ("EURUSD", "buy", "3M", 25.0):
        raise RuntimeError(f"unexpected values: {rfq.model_dump()}")
    return "EURUSD buy 25m 3M"


def check_cognee() -> str:
    from agents import memory

    async def run() -> str:
        await memory.connect()
        marker = f"setup-check-{uuid.uuid4().hex[:6]}"
        await memory.remember(f"The setup check marker is {marker}.", "setup_check")
        results = await memory.recall("What is the setup check marker?", ["setup_check"])
        if marker not in str(results):
            raise RuntimeError("recall did not return the remembered fact")
        return f"remembered and recalled {marker}"

    return asyncio.run(run())


def check_mongodb() -> str:
    from engine.audit import get_collection

    col = get_collection("setup_check")
    marker = uuid.uuid4().hex
    inserted = col.insert_one({"marker": marker}).inserted_id
    try:
        found = col.find_one({"_id": inserted})
        if not found or found.get("marker") != marker:
            raise RuntimeError("document not read back")
    finally:
        col.delete_one({"_id": inserted})
    return "insert, read, delete ok"


def check_contracts() -> str:
    from agents import fake_interface as fake
    from shared.contracts import RFQ, Constraint, Decision, DecisionStatus, Outcome

    rfq = fake.parse_rfq("can you show me 25m EURUSD 3M, I'm a buyer")
    assert isinstance(rfq, RFQ)
    cs = fake.get_constraints(rfq)
    assert cs and all(isinstance(c, Constraint) for c in cs)
    decision = Decision(rfq_id=rfq.id, status=DecisionStatus.AUTO_QUOTE, price=1.0878, round=1)
    assert isinstance(fake.write_reply(rfq, decision), str)
    assert fake.record_outcome(Outcome(rfq_id=rfq.id, won=True, final_margin=0.5, rounds=1)) is None
    assert fake.record_sales_decision("quillon", "tier", "tier_3") is None
    return f"{len(cs)} fake constraints"


def main() -> int:
    check("1. .env variables", check_env)
    check("2. Ollama + GEMMA_MODEL", check_ollama)
    check("3. chat_json -> RFQ", check_chat_json)
    check("4. Cognee Cloud remember/recall", check_cognee)
    check("5. MongoDB insert/read/delete", check_mongodb)
    check("6. Contracts + fake_interface", check_contracts)
    passed = sum(ok for _, ok in RESULTS)
    print(f"\n{passed}/{len(RESULTS)} checks passed")
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
