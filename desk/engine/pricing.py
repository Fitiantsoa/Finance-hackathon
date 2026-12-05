"""Pricing from mocked market data. Owner: Person B."""
from __future__ import annotations

import json

from shared.config import DATA_DIR
from shared.contracts import RFQ


def load_market() -> dict:
    return json.loads((DATA_DIR / "market_prices.json").read_text())


def mid_price(rfq: RFQ) -> float:
    # TODO(Person B): look up the mid for rfq.pair / rfq.tenor in market_prices.json.
    raise NotImplementedError("TODO(Person B): mid_price")


def client_price(rfq: RFQ, margin_pips: float) -> float:
    # TODO(Person B): mid +/- margin depending on rfq.side.
    raise NotImplementedError("TODO(Person B): client_price")
