"""Run from desk/:  python -m unittest discover tests -v"""
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import isolation  # noqa: E402,F401  (must come before engine/ imports)

from engine.pricing import (  # noqa: E402
    INTERNAL_FIELDS, QUOTE_VALIDITY_SECONDS, build_price, client_view, is_expired,
)
from shared.contracts import RFQ  # noqa: E402

T0 = datetime(2026, 12, 5, 10, 0, 0, tzinfo=timezone.utc)


def rfq(pair="EURUSD", side="buy", notional=25.0, tenor="3M"):
    return RFQ(id="t", client="brightmoor", pair=pair, side=side, notional=notional, tenor=tenor, raw_text="")


class Direction(unittest.TestCase):
    def test_buy_above_sell_below_symmetric(self):
        buy = build_price(rfq(side="buy"), margin_pips=1.0, now=T0)
        sell = build_price(rfq(side="sell"), margin_pips=1.0, now=T0)
        mid = buy.forward_mid
        self.assertGreater(buy.final_price, mid)
        self.assertLess(sell.final_price, mid)
        self.assertAlmostEqual(buy.final_price - mid, mid - sell.final_price, places=9)
        self.assertEqual(buy.final_price, 1.08772)   # 1.0875 + 2.125 pips, rounded up
        self.assertEqual(sell.final_price, 1.08728)  # 1.0875 - 2.125 pips, rounded down


class ForwardPoints(unittest.TestCase):
    def test_3m_moves_the_mid_spot_does_not(self):
        spot = build_price(rfq(tenor="SPOT"), margin_pips=0.5, now=T0)
        fwd = build_price(rfq(tenor="3M"), margin_pips=0.5, now=T0)
        self.assertEqual(spot.forward_points, 0)
        self.assertEqual(spot.forward_mid, spot.spot_mid)
        self.assertEqual(fwd.forward_points, 25)
        self.assertAlmostEqual(fwd.forward_mid, 1.08500 + 25 * 0.0001, places=9)

    def test_negative_points_for_usdjpy(self):
        b = build_price(rfq(pair="USDJPY", tenor="3M"), margin_pips=1.0, now=T0)
        self.assertAlmostEqual(b.forward_mid, 151.200 - 120 * 0.01, places=9)


class Spread(unittest.TestCase):
    def test_size_factor(self):
        cases = [(5, 1.0), (10, 1.0), (25, 1.5), (50, 1.5), (80, 2.0)]
        for notional, factor in cases:
            b = build_price(rfq(notional=notional, tenor="1M"), margin_pips=0.5, now=T0)
            self.assertEqual(b.size_factor, factor, notional)
            self.assertAlmostEqual(b.spread, 1.0 * factor)

    def test_vol_factor_doubles_spread(self):
        normal = build_price(rfq(), margin_pips=1.0, now=T0)
        high = build_price(rfq(), margin_pips=1.0, vol_regime="high", now=T0)
        self.assertEqual(high.vol_factor, 2.0)
        self.assertAlmostEqual(high.spread, 2 * normal.spread)
        self.assertGreater(high.final_price, normal.final_price)

    def test_unknown_regime_rejected(self):
        with self.assertRaises(ValueError):
            build_price(rfq(), margin_pips=1.0, vol_regime="crazy")


class Skew(unittest.TestCase):
    def test_positive_skew_is_better_for_client(self):
        for side in ("buy", "sell"):
            base = build_price(rfq(side=side), margin_pips=1.0, now=T0)
            axed = build_price(rfq(side=side), margin_pips=1.0, skew_pips=0.4, now=T0)
            self.assertLess(abs(axed.final_price - axed.forward_mid), abs(base.final_price - base.forward_mid), side)
            self.assertAlmostEqual(axed.total_markup_pips, base.total_markup_pips - 0.4)

    def test_markup_never_below_zero(self):
        for side in ("buy", "sell"):
            b = build_price(rfq(side=side, tenor="SPOT", notional=5), margin_pips=0.0, skew_pips=5.0, now=T0)
            self.assertEqual(b.total_markup_pips, 0)
            self.assertEqual(b.final_price, b.forward_mid)
            self.assertTrue(b.warnings)
            self.assertEqual(b.markup_pnl_usd, 0)


class PipsAndRounding(unittest.TestCase):
    def test_jpy_pip_and_3_decimals(self):
        buy = build_price(rfq(pair="USDJPY", notional=10, tenor="3M"), margin_pips=1.0, now=T0)
        sell = build_price(rfq(pair="USDJPY", side="sell", notional=10, tenor="3M"), margin_pips=1.0, now=T0)
        # mid 150.000, markup 0.75 + 1.0 = 1.75 pips of 0.01
        self.assertEqual(buy.final_price, 150.018)   # 150.0175 rounded up
        self.assertEqual(sell.final_price, 149.982)  # 149.9825 rounded down

    def test_rounding_in_bank_favour(self):
        # EURUSD SPOT 1m, margin 0.1: markup 0.25 + 0.1 = 0.35 pips -> 1.085035 / 1.084965
        buy = build_price(rfq(tenor="SPOT", notional=1), margin_pips=0.1, now=T0)
        sell = build_price(rfq(side="sell", tenor="SPOT", notional=1), margin_pips=0.1, now=T0)
        self.assertEqual(buy.final_price, 1.08504)
        self.assertEqual(sell.final_price, 1.08496)

    def test_exact_price_is_not_moved(self):
        # SPOT 5m, margin 0.75: markup 0.25 + 0.75 = 1.0 pip, exactly representable
        b = build_price(rfq(tenor="SPOT", notional=5), margin_pips=0.75, now=T0)
        self.assertEqual(b.final_price, 1.08510)


class PnL(unittest.TestCase):
    def test_eurusd_25m_1pip_is_2500_usd(self):
        b = build_price(rfq(), margin_pips=1.0, now=T0)
        self.assertEqual(b.margin_pnl_usd, 2500.0)
        self.assertEqual(b.markup_pnl_usd, 5312.5)   # 25m * 2.125 pips

    def test_usdjpy_converted_to_usd(self):
        b = build_price(rfq(pair="USDJPY", notional=10, tenor="3M"), margin_pips=1.0, now=T0)
        # 10m * 1 pip * 0.01 = 100,000 JPY / 151.20 = 661.38 USD
        self.assertEqual(b.margin_pnl_usd, round(100_000 / 151.2, 2))


class Validity(unittest.TestCase):
    def test_expires_after_20_seconds(self):
        b = build_price(rfq(), margin_pips=1.0, now=T0)
        self.assertEqual(QUOTE_VALIDITY_SECONDS, 20)
        self.assertEqual(b.valid_until, T0 + timedelta(seconds=20))
        self.assertFalse(is_expired(b, T0 + timedelta(seconds=19.9)))
        self.assertTrue(is_expired(b, T0 + timedelta(seconds=20)))


class ClientView(unittest.TestCase):
    def test_only_public_fields(self):
        view = client_view(build_price(rfq(), margin_pips=1.0, skew_pips=0.4, now=T0))
        self.assertEqual(set(view), {"pair", "tenor", "side", "notional", "final_price", "valid_until"})
        self.assertFalse(set(view) & INTERNAL_FIELDS)


if __name__ == "__main__":
    unittest.main()
