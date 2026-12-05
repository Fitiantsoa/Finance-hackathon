"""Client FX price, built in layers from mocked market data. Owner: Person B.

    mid    = spot_mid + forward_points * pip                      (forward_points = 0 for SPOT)
    spread = BASE_SPREAD[tenor] * size_factor * vol_factor        (pips, half on each side of the mid)
    markup = spread / 2 + margin - skew                           (pips, clamped at 0)
    price  = mid + markup * pip  if the client buys,  mid - markup * pip  if the client sells

Rounded to 5 decimals (3 for JPY pairs), always in the bank's favour.
All numbers are simplified demo values.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from functools import lru_cache

from pydantic import BaseModel, Field

from shared.config import DATA_DIR
from shared.contracts import RFQ, Side, Tenor

# --- Demo constants -------------------------------------------------------------------

# Trader base spread in pips, by tenor (full width: half goes on each side of the mid).
BASE_SPREAD_PIPS: dict[str, float] = {"SPOT": 0.5, "1W": 0.8, "1M": 1.0, "3M": 1.5, "1Y": 3.0}

# Size factor: (max notional in millions, factor). Above the last threshold -> SIZE_FACTOR_ABOVE.
SIZE_FACTORS: list[tuple[float, float]] = [(10, 1.0), (50, 1.5)]
SIZE_FACTOR_ABOVE = 2.0

# Volatility factor by market regime.
VOL_FACTORS: dict[str, float] = {"normal": 1.0, "high": 2.0}

# Typical sales margin ranges in pips by client tier (for fake agents and tests; pricing
# itself takes the margin as an input, decided by the arbiter and the negotiation).
MARGIN_RANGE_BY_TIER: dict[int, tuple[float, float]] = {1: (0.2, 0.8), 2: (0.5, 1.5), 3: (1.0, 2.5)}
MARGIN_STEP_PIPS = 0.1

PIP_JPY = Decimal("0.01")
PIP_DEFAULT = Decimal("0.0001")
DECIMALS_JPY = 3
DECIMALS_DEFAULT = 5

QUOTE_VALIDITY_SECONDS = 20

# Fields the client must never see. client_view() whitelists, so this is documentation
# and a guard for tests.
INTERNAL_FIELDS = {"skew", "base_spread", "size_factor", "vol_factor", "spread",
                   "margin", "total_markup_pips", "margin_pnl_usd", "markup_pnl_usd", "warnings"}


class PriceBreakdown(BaseModel):
    """Every pricing layer, for the sales and trader views. Never send this to the client:
    use client_view()."""
    pair: str
    tenor: Tenor
    side: Side
    notional: float = Field(description="millions of the first currency")
    spot_mid: float
    forward_points: float = Field(description="pips, 0 for SPOT")
    forward_mid: float = Field(description="the mid the price is built on (= spot_mid for SPOT)")
    base_spread: float = Field(description="pips, by tenor")
    size_factor: float
    vol_factor: float
    spread: float = Field(description="pips, base_spread * size_factor * vol_factor")
    skew: float = Field(description="INTERNAL: trader axe in pips, positive = better for the client. "
                                    "Never shown to the client.",
                        json_schema_extra={"internal": True})
    margin: float = Field(description="sales margin in pips")
    total_markup_pips: float = Field(description="spread/2 + margin - skew, clamped at 0")
    final_price: float
    margin_pnl_usd: float
    markup_pnl_usd: float = Field(description="P&L of the whole markup (spread half + margin - skew)")
    quoted_at: datetime
    valid_until: datetime
    warnings: list[str] = Field(default_factory=list)


# --- Market data ----------------------------------------------------------------------

@lru_cache(maxsize=1)
def load_market() -> dict:
    return json.loads((DATA_DIR / "market_prices.json").read_text())


def pip_size(pair: str) -> Decimal:
    return PIP_JPY if "JPY" in pair.upper() else PIP_DEFAULT


def price_decimals(pair: str) -> int:
    return DECIMALS_JPY if "JPY" in pair.upper() else DECIMALS_DEFAULT


def _pair_data(pair: str) -> dict:
    pairs = load_market()["pairs"]
    if pair not in pairs:
        raise ValueError(f"no market data for {pair}")
    return pairs[pair]


def forward_points(pair: str, tenor: str) -> float:
    if tenor == "SPOT":
        return 0.0
    points = _pair_data(pair)["forward_points"]
    if tenor not in points:
        raise ValueError(f"no forward points for {pair} {tenor}")
    return float(points[tenor])


def size_factor(notional: float) -> float:
    for max_notional, factor in SIZE_FACTORS:
        if notional <= max_notional:
            return factor
    return SIZE_FACTOR_ABOVE


def vol_factor(regime: str) -> float:
    if regime not in VOL_FACTORS:
        raise ValueError(f"unknown volatility regime {regime!r}, expected one of {sorted(VOL_FACTORS)}")
    return VOL_FACTORS[regime]


def _to_usd(amount: Decimal, pair: str) -> Decimal:
    """Convert an amount in the pair's second currency to USD."""
    quote_ccy = pair[3:]
    if quote_ccy == "USD":
        return amount
    if quote_ccy == "JPY":
        return amount / Decimal(str(_pair_data("USDJPY")["spot_mid"]))
    raise ValueError(f"no USD conversion for {quote_ccy}")


def _d(x: float) -> Decimal:
    return Decimal(str(x))


# --- Public API -----------------------------------------------------------------------

def build_price(rfq: RFQ, margin_pips: float, skew_pips: float = 0.0, vol_regime: str = "normal",
                now: datetime | None = None) -> PriceBreakdown:
    if margin_pips < 0:
        raise ValueError("margin_pips must be >= 0")
    pair, tenor = rfq.pair.upper(), rfq.tenor
    pip = pip_size(pair)
    warnings: list[str] = []

    spot = _d(_pair_data(pair)["spot_mid"])
    fwd_pts = forward_points(pair, tenor)
    mid = spot + _d(fwd_pts) * pip

    base = BASE_SPREAD_PIPS[tenor]
    s_factor = size_factor(rfq.notional)
    v_factor = vol_factor(vol_regime)
    spread = _d(base) * _d(s_factor) * _d(v_factor)

    markup = spread / 2 + _d(margin_pips) - _d(skew_pips)
    if markup < 0:
        warnings.append(f"Total markup was {float(markup):g} pips (skew larger than spread/2 + margin): "
                        "clamped to 0, the bank never quotes through the mid.")
        markup = Decimal(0)

    quantum = Decimal(1).scaleb(-price_decimals(pair))
    if rfq.side == "buy":   # bank sells: above the mid, round up
        price = (mid + markup * pip).quantize(quantum, rounding=ROUND_CEILING)
    else:                   # bank buys: below the mid, round down
        price = (mid - markup * pip).quantize(quantum, rounding=ROUND_FLOOR)

    notional_units = _d(rfq.notional) * Decimal(1_000_000)
    margin_pnl = _to_usd(notional_units * _d(margin_pips) * pip, pair)
    markup_pnl = _to_usd(notional_units * markup * pip, pair)

    quoted_at = now or datetime.now(timezone.utc)
    return PriceBreakdown(
        pair=pair, tenor=tenor, side=rfq.side, notional=rfq.notional,
        spot_mid=float(spot), forward_points=fwd_pts, forward_mid=float(mid),
        base_spread=base, size_factor=s_factor, vol_factor=v_factor, spread=float(spread),
        skew=skew_pips, margin=margin_pips, total_markup_pips=float(markup),
        final_price=float(price),
        margin_pnl_usd=round(float(margin_pnl), 2), markup_pnl_usd=round(float(markup_pnl), 2),
        quoted_at=quoted_at, valid_until=quoted_at + timedelta(seconds=QUOTE_VALIDITY_SECONDS),
        warnings=warnings,
    )


def client_view(breakdown: PriceBreakdown) -> dict:
    """The only pricing data the client may see."""
    return {
        "pair": breakdown.pair,
        "tenor": breakdown.tenor,
        "side": breakdown.side,
        "notional": breakdown.notional,
        "final_price": breakdown.final_price,
        "valid_until": breakdown.valid_until,
    }


def is_expired(breakdown: PriceBreakdown, now: datetime | None = None) -> bool:
    """A quote is firm for QUOTE_VALIDITY_SECONDS. Expired quotes must be recomputed."""
    return (now or datetime.now(timezone.utc)) >= breakdown.valid_until
