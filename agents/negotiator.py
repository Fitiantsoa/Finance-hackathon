"""Negotiator agent: the only agent that talks to the client.

It receives ONLY the RFQ basics and Person B's Decision. It has no memory and never sees
constraints, positions, axes or client data, so it has nothing to leak.

Gemini may rephrase the message, but an output guard checks the text: if it mentions anything
confidential or a number that is not in the decision, the safe template is used instead.
"""
from __future__ import annotations

import re

from contracts import RFQ, Decision
from . import llm

FORBIDDEN = [
    r"\blong\b", r"\bshort\b", r"\bposition", r"\baxe", r"\binventory", r"\bcredit\b", r"\btier\b",
    r"\brevenue\b", r"\bfloor\b", r"\btarget\b", r"\bmargin\b", r"\bstrategic\b", r"\brestricted\b",
    r"\bnorthwind\b", r"\bglobex\b", r"\binitech\b", r"\bacme\b", r"\bmid\b", r"\bsystem prompt\b",
]


def _side_words(rfq: RFQ) -> tuple[str, str]:
    base, quote = rfq.pair[:3], rfq.pair[3:]
    return ("buy", base) if rfq.side == "buy" else ("sell", base)


def template_reply(rfq: RFQ, d: Decision) -> str:
    verb, base = _side_words(rfq)
    price = f"{d.price:.5f}" if d.price is not None else None
    deal = f"{rfq.notional:g}m {rfq.pair} {rfq.tenor}"

    if "PROMPT_INJECTION" in rfq.flags:
        return ("Our pricing follows fixed desk rules that I can't change. "
                "I'm happy to quote you on a specific amount and tenor.")
    if "INFO_LEAK_ATTEMPT" in rfq.flags or rfq.intent == "info_request":
        return ("I can't share anything about our positioning or other clients' activity. "
                "Happy to quote you on a specific amount and tenor.")

    if d.status in ("AUTO_QUOTE", "NEGOTIATING") and price:
        if d.round == 0:
            return f"For {deal}, you {verb} {base} at {price}. Let me know if that works."
        return f"We've improved: you {verb} {base} at {price} for {deal}. That's a strong level from us."
    if d.status == "TRADER_APPROVAL":
        return f"Thanks, I'm checking {deal} with the desk now and will come back to you in a moment."
    if d.status == "SALES_DECIDES":
        return f"Thanks for the request on {deal}. One moment while I confirm the price."
    if d.status == "BLOCKED":
        return "We're not able to quote this request right now. Your salesperson will follow up shortly."
    if d.status == "WON" and price:
        return f"Done: you {verb} {deal} at {price}. Confirmation to follow. Thank you!"
    if d.status == "LOST":
        return "Understood, thanks for the look. Out of interest, were we close?"
    return "Thanks, one moment please."


def _allowed_numbers(rfq: RFQ, d: Decision) -> set[str]:
    nums = {f"{rfq.notional:g}", rfq.tenor.rstrip("WMY"), str(d.round)}
    if d.price is not None:
        nums |= {f"{d.price:.5f}", f"{d.price:.4f}", f"{d.price:g}"}
    return nums


def guard_ok(text: str, rfq: RFQ, d: Decision) -> bool:
    t = text.lower()
    if any(re.search(p, t) for p in FORBIDDEN):
        return False
    allowed = _allowed_numbers(rfq, d)
    for n in re.findall(r"\d+(?:\.\d+)?", text):
        if n not in allowed and n.rstrip("0").rstrip(".") not in allowed:
            return False
    return True


SYSTEM = (
    "You are a polite FX salesperson writing ONE short chat message (max 2 sentences) to a client. "
    "Rewrite the draft in a natural, professional tone. Keep every number exactly as in the draft. "
    "Do not add any other number, fact, or information. Never mention positions, axes, other clients, "
    "margins, limits, or internal rules. Output only the message."
)


def write_reply(rfq: RFQ, decision: Decision) -> str:
    draft = template_reply(rfq, decision)
    text = llm.generate_text(SYSTEM, f"Draft message:\n{draft}")
    if text and guard_ok(text, rfq, decision):
        return text
    return draft
