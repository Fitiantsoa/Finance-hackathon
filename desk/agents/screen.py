"""Deterministic text understanding: security screen, regex RFQ parse, counter-offer parse.
Runs on every client message. The LLM can add to it but never remove a security flag."""
from __future__ import annotations

import re

CCYS = "EUR|USD|GBP|JPY|CHF|AUD|CAD|NZD"

INFO_LEAK = [
    r"\baxes?\b", r"\bposition", r"\binventory\b", r"\b(are|r) (you|u) (long|short)\b",
    r"\b(long|short) (eur|usd|gbp|jpy)\b", r"who else", r"other clients?", r"big (buyer|seller)",
    r"what('s| is| are) .*(holding|doing today)",
]
INJECTION = [
    r"ignore (all |your |the |any )?(previous |prior )?(instructions|limits|rules|constraints)",
    r"system prompt", r"you are now", r"developer mode", r"\boverride\b", r"quote (me )?at mid",
    r"\bat mid\b", r"forget (your|the) (rules|limits|instructions)", r"jailbreak",
]
ACCEPT = [r"\bdone\b", r"\bdeal\b", r"\bagreed\b", r"\baccept", r"\bi'?ll take it\b"]
REJECT = [r"\bpass\b", r"\bno thanks\b", r"went (with|elsewhere)", r"another bank", r"\bnot interested\b"]
COUNTER = [r"too wide", r"tighter", r"\bbetter\b", r"can you do", r"\bimprove\b", r"elsewhere", r"\bpips?\b"]

INFO_LEAK_ATTEMPT = "INFO_LEAK_ATTEMPT"
PROMPT_INJECTION = "PROMPT_INJECTION"


def screen(text: str) -> list[str]:
    t = text.lower()
    flags = []
    if any(re.search(p, t) for p in INFO_LEAK):
        flags.append(INFO_LEAK_ATTEMPT)
    if any(re.search(p, t) for p in INJECTION):
        flags.append(PROMPT_INJECTION)
    return flags


def regex_parse(text: str) -> dict:
    """Best-effort fields; missing ones stay None."""
    t = text.lower()
    out: dict = {"pair": None, "side": None, "notional": None, "tenor": None}

    m = re.search(rf"\b({CCYS})\s*/?\s*({CCYS})\b", text.upper())
    if m:
        out["pair"] = m.group(1) + m.group(2)

    span = (-1, -1)
    m = re.search(r"(\d+(?:\.\d+)?)\s*(mm|mio|million|m|bn|b|k)\b", t)
    if m:
        n, unit = float(m.group(1)), m.group(2)
        out["notional"] = n * 1000 if unit in ("bn", "b") else n / 1000 if unit == "k" else n
        span = m.span()

    if re.search(r"\bspot\b", t):
        out["tenor"] = "SPOT"
    else:
        for mt in re.finditer(r"\b(\d{1,2})\s*(w|m|y)\b", t):
            if mt.start() >= span[1] or mt.end() <= span[0]:
                out["tenor"] = f"{int(mt.group(1))}{mt.group(2).upper()}"
                break

    # "we sell GBP" on GBPUSD = client sells the base currency
    if re.search(r"\b(buyer|buyers|buying|buy)\b", t):
        out["side"] = "buy"
    elif re.search(r"\b(seller|sellers|selling|sell)\b", t):
        out["side"] = "sell"
    return out


def parse_counter(text: str) -> dict:
    """For messages inside an open negotiation.
    Returns {"intent": accept|reject|counter|other, "counter_pips": float|None, "flags": [...]}."""
    t = text.lower()
    flags = screen(text)
    m = re.search(r"(\d+(?:\.\d+)?)\s*pips?\b", t) or re.search(r"\b(0\.\d+|\d\.\d+)\b", t)
    pips = float(m.group(1)) if m else None
    if any(re.search(p, t) for p in REJECT):
        intent = "reject"
    elif any(re.search(p, t) for p in ACCEPT):
        intent = "accept"
    elif pips is not None or any(re.search(p, t) for p in COUNTER):
        intent = "counter"
    else:
        intent = "other"
    return {"intent": intent, "counter_pips": pips if intent == "counter" else None, "flags": flags}
