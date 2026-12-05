"""Agent-to-agent negotiation: the client's agent against the bank's (trader) agent. Pure, deterministic code.

Each side only knows its own limits:
- bank agent: opens at the price for the target margin, never goes past the price for the floor margin
  (both from the arbiter's range, built by engine/pricing.py with the trader's axe and the market);
- client agent: opens at the client's ideal price, never goes past the client's limit.

Both concede on the same schedule (criteria "concessions"). When the offers cross, the deal is struck in
the middle of the remaining gap, inside both limits, rounded in the bank's favour to the price precision.
If the bank's floor is worse than the client's limit, there is no zone of agreement: a human decides
(the trader may go below the floor, or the client may accept the bank's best price).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import ROUND_CEILING, Decimal

from engine.pricing import PriceBreakdown, build_price, pip_size, price_decimals
from shared.contracts import RFQ


@dataclass
class Round:
    n: int
    bank: float          # bank agent's offer
    client: float        # client agent's bid


@dataclass
class Result:
    outcome: str                         # "deal" | "no_zone"
    rounds: list[Round] = field(default_factory=list)
    price: float | None = None           # deal price
    bank_best: float | None = None       # the bank's last offer (its floor)
    client_best: float | None = None     # the client's last bid (its limit)
    gap_pips: float = 0.0                # how far apart the limits are when there is no zone


def bank_levels(rfq: RFQ, floor: float, target: float, skew: float, vol_regime: str
                ) -> tuple[PriceBreakdown, PriceBreakdown]:
    """(opening, floor) price breakdowns of the bank agent."""
    return (build_price(rfq, target, skew_pips=skew, vol_regime=vol_regime),
            build_price(rfq, floor, skew_pips=skew, vol_regime=vol_regime))


def _x(price: float, side: str) -> Decimal:
    """Map a price to 'cost for the client' (lower is better for the client) whatever the side."""
    return Decimal(str(price)) if side == "buy" else -Decimal(str(price))


def _p(x: Decimal, side: str) -> float:
    return float(x if side == "buy" else -x)


def run(rfq: RFQ, bank_open: float, bank_floor: float, client_target: float, client_limit: float,
        schedule: list[float] | None = None) -> Result:
    side = rfq.side
    q = Decimal(1).scaleb(-price_decimals(rfq.pair))
    sched = [Decimal(str(f)) for f in (schedule or [0.0, 0.25, 0.5, 0.75, 1.0])]
    if sched[-1] != 1:
        sched.append(Decimal(1))
    b0, bmin = _x(bank_open, side), _x(bank_floor, side)
    c0, cmax = _x(client_target, side), _x(client_limit, side)
    bmin = min(bmin, b0)

    def snap(x: Decimal, up: bool) -> Decimal:
        return x.quantize(q, rounding=ROUND_CEILING) if up else -((-x).quantize(q, rounding=ROUND_CEILING))

    cmax = snap(cmax, up=False)             # client limits on the price grid, never past what the client said
    c0 = min(snap(c0, up=False), cmax)      # an ideal price past the limit makes no sense

    rounds: list[Round] = []
    prev_b = prev_c = None
    for n, f in enumerate(sched):
        b = snap(b0 - (b0 - bmin) * f, up=True)        # bank never below its floor (rounded in its favour)
        c = snap(c0 + (cmax - c0) * f, up=False)       # client never past its limit
        rounds.append(Round(n, _p(b, side), _p(c, side)))
        if b <= c:                                      # offers crossed
            if prev_b is None:                          # the client agent takes the first offer as it is
                price = b
            else:
                lo, hi = max(bmin, prev_c), min(cmax, prev_b)
                price = min(max(snap((lo + hi) / 2, up=True), lo), hi)
            return Result("deal", rounds, price=_p(price, side), bank_best=_p(b, side), client_best=_p(c, side))
        prev_b, prev_c = b, c
    gap = (bmin - cmax) / Decimal(str(pip_size(rfq.pair)))
    return Result("no_zone", rounds, bank_best=_p(bmin, side), client_best=_p(cmax, side),
                  gap_pips=float(round(gap, 1)))


def margin_at(rfq: RFQ, price: float, ref: PriceBreakdown) -> float:
    """Sales margin (pips) that corresponds to a negotiated price, using the same pricing layers."""
    pip = float(pip_size(rfq.pair))
    markup = (price - ref.forward_mid) / pip if rfq.side == "buy" else (ref.forward_mid - price) / pip
    return round(markup - ref.spread / 2 + ref.skew, 2)
