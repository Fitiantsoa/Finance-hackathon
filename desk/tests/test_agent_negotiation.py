"""Agent-to-agent negotiation, the client's agent and the criteria store. Run from desk/: python -m pytest tests"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import isolation  # noqa: E402,F401  (must come before engine/ imports)

from agents import client_agent as CA  # noqa: E402
from engine import agent_negotiation as AN  # noqa: E402
from engine import audit  # noqa: E402
from engine import criteria as CR  # noqa: E402
from shared.contracts import RFQ  # noqa: E402


def rfq(side="buy", pair="EURUSD"):
    return RFQ(id="t", client="brightmoor", pair=pair, side=side, notional=10, tenor="3M", raw_text="")


class Negotiation(unittest.TestCase):
    def test_crossing_offers_meet_in_the_middle_rounded_for_the_bank(self):
        r = AN.run(rfq("buy"), bank_open=1.0880, bank_floor=1.0870, client_target=1.0860, client_limit=1.0875)
        self.assertEqual(r.outcome, "deal")
        self.assertEqual(r.price, 1.08719)          # middle of 1.08712..1.08725, rounded up (bank's favour)
        self.assertEqual([x.bank for x in r.rounds], [1.088, 1.08775, 1.0875, 1.08725, 1.087])
        self.assertTrue(1.0870 <= r.price <= 1.0875)

    def test_sell_side_is_symmetric(self):
        r = AN.run(rfq("sell"), bank_open=1.0860, bank_floor=1.0870, client_target=1.0880, client_limit=1.0865)
        self.assertEqual(r.outcome, "deal")
        self.assertEqual(r.price, 1.08681)          # middle of 1.08675..1.08688, rounded down (bank pays less)
        self.assertTrue(1.0865 <= r.price <= 1.0870)

    def test_client_takes_an_opening_already_inside_its_wishes(self):
        r = AN.run(rfq("buy"), bank_open=1.0870, bank_floor=1.0868, client_target=1.0872, client_limit=1.0880)
        self.assertEqual((r.outcome, r.price, len(r.rounds)), ("deal", 1.087, 1))

    def test_no_zone_reports_both_best_prices_and_the_gap(self):
        r = AN.run(rfq("buy"), bank_open=1.0880, bank_floor=1.0876, client_target=1.0860, client_limit=1.0870)
        self.assertEqual((r.outcome, r.bank_best, r.client_best, r.gap_pips), ("no_zone", 1.0876, 1.087, 6.0))

    def test_jpy_precision(self):
        r = AN.run(rfq("buy", "USDJPY"), bank_open=150.30, bank_floor=150.20, client_target=150.00, client_limit=150.25)
        self.assertEqual(r.outcome, "deal")
        self.assertEqual(round(r.price, 3), r.price)
        self.assertTrue(150.20 <= r.price <= 150.25)


class ClientAgent(unittest.TestCase):
    def test_two_prices_buyer_and_seller(self):
        self.assertEqual(CA.limits_from("buy 25m EURUSD 3M between 1.0880 and 1.0870", "buy"), CA.Limits(1.087, 1.088))
        self.assertEqual(CA.limits_from("min 1.0870 max 1.0880", "sell"), CA.Limits(1.088, 1.087))

    def test_price_at_the_end_of_a_sentence(self):
        self.assertEqual(CA.limits_from("I want to buy 25m EURUSD 3M between 1.08720 and 1.08810.", "buy", 1.0875),
                         CA.Limits(1.0872, 1.0881))

    def test_amounts_and_far_prices_are_not_limits(self):
        self.assertIsNone(CA.limits_from("buy 25.5m EURUSD 3M", "buy", 1.0875))
        self.assertIsNone(CA.limits_from("buy 25m EURUSD at 1.50", "buy", 1.0875))

    def test_one_price_is_the_limit_and_the_agent_opens_at_the_mid(self):
        self.assertEqual(CA.limits_from("max 1.0890", "buy", 1.0875), CA.Limits(1.0875, 1.089))

    def test_accept_and_decline(self):
        self.assertTrue(CA.is_accept("OK accept"))
        self.assertFalse(CA.is_accept("not ok"))
        self.assertTrue(CA.is_decline("no, cancel"))


class Criteria(unittest.TestCase):
    def setUp(self):
        CR.reset()

    def test_defaults_then_saved_values_win(self):
        self.assertEqual(CR.sales_margins(2), (0.5, 1.5))
        CR.put("sales", {"tier_2": {"target_margin": 2.0}}, by="anna")
        self.assertEqual(CR.sales_margins(2), (0.5, 2.0))
        self.assertTrue(str(CR.FALLBACK_PATH).startswith(str(audit.RUNTIME_DIR)))

    def test_client_limits_are_not_written_to_the_audit(self):
        CR.put("client:brightmoor", {"last_request": {"limit": 1.08917}}, by="brightmoor")
        self.assertNotIn("1.08917", str(audit.get_events(limit=5)))
