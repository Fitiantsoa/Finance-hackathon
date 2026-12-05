"""The client's own agent: reads what the client wants (pair, side, amount, tenor) and the client's
min / max price, then negotiates for the client inside those limits. It works for the client: the
limits are private to the client side and are never given to the bank's agents.

Buying: min = ideal price, max = limit (never pay more).  Selling: max = ideal, min = limit.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

# A price has a decimal point and is not an amount ("25.5m") nor a tenor.
PRICE_RE = re.compile(r"(?<![\d.])(\d{1,4}\.\d{1,6})(?!\d|\.\d|\s*(?:m\b|mio|mm\b|k\b|bn|million|pips?))",
                      re.IGNORECASE)
ACCEPT_RE = re.compile(r"\b(accept|ok|okay|yes|deal|done|agreed|go ahead|fine)\b", re.IGNORECASE)
DECLINE_RE = re.compile(r"\b(no|keep|cancel|pass|decline|not)\b", re.IGNORECASE)
MAX_DISTANCE = 0.05          # a limit more than 5 % away from the market is a typo


@dataclass
class Limits:
    target: float        # ideal price, where the client agent opens
    limit: float         # never worse than this


def prices_in(text: str, market_mid: float | None = None) -> list[float]:
    out = [float(m) for m in PRICE_RE.findall(text)]
    if market_mid:
        out = [p for p in out if abs(p - market_mid) / market_mid <= MAX_DISTANCE]
    return out


def limits_from(text: str, side: str, market_mid: float | None = None) -> Limits | None:
    """Two prices: min and max. One price: it is the limit, the agent opens at the market mid."""
    ps = sorted(prices_in(text, market_mid))
    if not ps:
        return None
    lo, hi = (ps[0], ps[-1]) if len(ps) > 1 else (None, None)
    if lo is not None and lo != hi:
        return Limits(target=lo, limit=hi) if side == "buy" else Limits(target=hi, limit=lo)
    limit = ps[0]
    target = market_mid if market_mid is not None else limit
    target = min(target, limit) if side == "buy" else max(target, limit)
    return Limits(target=target, limit=limit)


def new_limit_from(text: str, side: str, market_mid: float | None = None) -> float | None:
    """'raise my max to 1.0890' -> 1.0890 (the single price in the message)."""
    ps = prices_in(text, market_mid)
    return ps[-1] if len(ps) == 1 else None


def is_accept(text: str) -> bool:
    return bool(ACCEPT_RE.search(text)) and not re.search(r"\bnot\b|\bdon'?t\b", text, re.IGNORECASE)


def is_decline(text: str) -> bool:
    return bool(DECLINE_RE.search(text)) and not is_accept(text)


def ask_limits(side: str) -> str:
    return ("What is your price range? Give me your ideal price and the highest price you would pay, "
            "e.g. “between 1.0870 and 1.0880”." if side == "buy" else
            "What is your price range? Give me your ideal price and the lowest price you would accept, "
            "e.g. “between 1.0870 and 1.0880”.")
