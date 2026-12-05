"""Run from desk/:  python -m unittest discover tests -v"""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import isolation  # noqa: E402,F401  (must come before engine/ imports)

from agents import fake_interface  # noqa: E402
from engine import arbiter, conflicts  # noqa: E402
from engine.arbiter import credit_exposure, evaluate, parse_skew  # noqa: E402
from shared.config import DATA_DIR  # noqa: E402
from shared.contracts import RFQ, Constraint, DecisionStatus as S  # noqa: E402

BIG_CREDIT = {"credit_limit": 1000.0, "credit_used": 0.0}


def setUpModule():
    # Never read or write the real data/sales_preferences.json from tests.
    global _tmp, _patch
    _tmp = tempfile.TemporaryDirectory()
    _patch = mock.patch.object(conflicts, "PREFERENCES_PATH", Path(_tmp.name) / "prefs.json")
    _patch.start()


def tearDownModule():
    _patch.stop()
    _tmp.cleanup()


def profile(tier=2, status="active", **kw):
    return {"name": "Test Co", "status": status, "tier": tier, **BIG_CREDIT, **kw}


def rfq(pair="EURUSD", side="buy", notional=25.0, tenor="3M", client="testco"):
    return RFQ(id="r1", client=client, pair=pair, side=side, notional=notional, tenor=tenor, raw_text="")


def C(agent, floor=None, target=None, veto=False, reason="ok"):
    return Constraint(agent=agent, floor=floor, target=target, veto=veto, reason=reason)


def names(result):
    return [c.name for c in result.checks]


class Kyc(unittest.TestCase):
    def test_unknown_client(self):
        r = evaluate(rfq(), [], None)
        self.assertEqual(r.decision.status, S.BLOCKED)
        self.assertEqual(r.decision.reasons, ["Client not onboarded (KYC)"])

    def test_inactive_client(self):
        r = evaluate(rfq(), [], profile(status="suspended"))
        self.assertEqual(r.decision.status, S.BLOCKED)
        self.assertEqual(r.decision.reasons, ["Client not onboarded (KYC)"])
        self.assertIn("suspended", r.checks[0].detail)


class Restricted(unittest.TestCase):
    def test_restricted_currency(self):
        for pair in ("USDRUB", "IRRUSD"):
            r = evaluate(rfq(pair=pair), [], profile())
            self.assertEqual(r.decision.status, S.BLOCKED, pair)
            self.assertEqual(r.decision.reasons, ["Restricted currency"])


class Veto(unittest.TestCase):
    def test_single_veto(self):
        r = evaluate(rfq(), [C("risk", veto=True, reason="open compliance alert")], profile())
        self.assertEqual(r.decision.status, S.BLOCKED)
        self.assertEqual(r.decision.reasons, ["risk: open compliance alert"])

    def test_multiple_vetoes_listed_in_priority_order(self):
        cs = [C("relationship", veto=True, reason="client in dispute"), C("risk", veto=True, reason="limit breach")]
        r = evaluate(rfq(), cs, profile())
        self.assertEqual(r.decision.reasons, ["risk: limit breach", "relationship: client in dispute"])


class Credit(unittest.TestCase):
    def test_forward_exposure_math(self):
        # USD base: no conversion. 40m * 0.10 (1Y) = 4.0m exposure
        self.assertAlmostEqual(credit_exposure(rfq(pair="USDJPY", notional=40, tenor="1Y")), 4.0)
        # EUR base: 25m EUR * 1.085 = 27.125m USD * 0.05 (3M) = 1.35625m
        self.assertAlmostEqual(credit_exposure(rfq(notional=25, tenor="3M")), 1.35625)

    def test_credit_exceeded(self):
        p = profile(credit_limit=2.0, credit_used=0.5)
        r = evaluate(rfq(pair="USDJPY", notional=40, tenor="1Y"), [], p)
        self.assertEqual(r.decision.status, S.BLOCKED)
        self.assertEqual(r.decision.reasons, ["Credit: exposure 4.0m would exceed limit 2.0m, 0.5m already used"])
        self.assertAlmostEqual(r.exposure, 4.0)

    def test_credit_just_fits(self):
        p = profile(credit_limit=2.0, credit_used=0.5)
        r = evaluate(rfq(pair="USDJPY", notional=15, tenor="1Y"), [], p)   # 1.5m: 0.5 + 1.5 = 2.0
        self.assertNotEqual(r.decision.status, S.BLOCKED)


class Conflict(unittest.TestCase):
    def test_conflict_flag(self):
        cs = [C("relationship", reason="CONFLICT: old note tier 1, new note tier 3")]
        r = evaluate(rfq(), cs, profile())
        self.assertEqual(r.decision.status, S.SALES_DECIDES)
        self.assertIn("relationship: old note tier 1, new note tier 3", r.decision.reasons)
        self.assertIsNone(r.decision.price)


class Disagreement(unittest.TestCase):
    def test_empty_range(self):
        cs = [C("relationship", target=0.4, reason="wants to win the client"), C("revenue", floor=0.6, reason="desk budget")]
        r = evaluate(rfq(), cs, profile())
        self.assertEqual(r.conflict.conflict_type, "margin:relationship_vs_revenue")
        self.assertEqual(r.decision.status, S.SALES_DECIDES)
        text = " ".join(r.decision.reasons)
        self.assertIn("revenue floor 0.6", text)
        self.assertIn("relationship floor none / target 0.4", text)
        self.assertEqual((r.floor, r.target), (0.6, 0.4))

    def test_default_floors_when_agents_give_none(self):
        r = evaluate(rfq(), [C("risk"), C("trader")], profile(tier=2))
        self.assertEqual((r.floor, r.target), (0.5, 1.5))
        r = evaluate(rfq(), [], profile(tier=1))
        self.assertEqual((r.floor, r.target), (0.2, 0.8))

    def test_default_never_creates_a_conflict(self):
        # agent target 0.3 is below the tier-2 default floor 0.5: the default yields
        r = evaluate(rfq(), [C("relationship", target=0.3)], profile(tier=2))
        self.assertEqual((r.floor, r.target), (0.3, 0.3))
        self.assertNotEqual(r.decision.status, S.SALES_DECIDES)


class FourEyes(unittest.TestCase):
    def assertApproval(self, r, text):
        self.assertEqual(r.decision.status, S.TRADER_APPROVAL)
        self.assertEqual(r.decision.price, r.breakdown.final_price)
        self.assertIn(text, r.decision.reasons[0])

    def test_size(self):
        self.assertApproval(evaluate(rfq(notional=60), [], profile()), "notional 60m > 50m")

    def test_1y(self):
        self.assertApproval(evaluate(rfq(notional=5, tenor="1Y"), [], profile()), "tenor 1Y")

    def test_high_volatility(self):
        self.assertApproval(evaluate(rfq(notional=5, tenor="SPOT"), [], profile(tier=1), vol_regime="high"),
                            "high volatility")

    def test_clamped_markup(self):
        cs = [C("trader", reason="SKEW:+5 very axed")]
        r = evaluate(rfq(notional=5, tenor="SPOT"), cs, profile(tier=1))
        self.assertApproval(r, "markup clamped")


class AutoQuoteAndNegotiate(unittest.TestCase):
    def test_auto_quote(self):
        r = evaluate(rfq(notional=5, tenor="SPOT"), [], profile(tier=1))
        self.assertEqual(r.decision.status, S.AUTO_QUOTE)
        self.assertEqual(r.breakdown.margin, 0.8)                 # target margin
        self.assertEqual(r.decision.price, r.breakdown.final_price)

    def test_auto_quote_limit_from_profile(self):
        r = evaluate(rfq(notional=5, tenor="SPOT"), [], profile(tier=1, auto_quote_limit=2))
        self.assertEqual(r.decision.status, S.NEGOTIATING)

    def test_negotiating(self):
        r = evaluate(rfq(notional=25, tenor="3M"), [C("trader", floor=0.7)], profile(tier=2))
        self.assertEqual(r.decision.status, S.NEGOTIATING)
        self.assertEqual((r.floor, r.target), (0.7, 1.5))
        self.assertEqual(r.breakdown.margin, 1.5)                 # first offer at target


class OrderAndChecks(unittest.TestCase):
    def test_veto_wins_over_credit(self):
        p = profile(credit_limit=1.0, credit_used=0.9)
        r = evaluate(rfq(notional=80, tenor="1Y"), [C("risk", veto=True, reason="compliance alert")], p)
        self.assertEqual(r.decision.reasons, ["risk: compliance alert"])
        self.assertIsNone(r.exposure)          # credit check never ran

    def test_checks_stop_at_deciding_check(self):
        r = evaluate(rfq(), [C("risk", veto=True, reason="x")], profile())
        self.assertEqual(names(r), ["kyc", "restricted_currency", "agent_veto"])
        self.assertFalse(r.checks[-1].passed)
        self.assertTrue(all(c.passed for c in r.checks[:-1]))

    def test_full_path_lists_every_check(self):
        r = evaluate(rfq(notional=25, tenor="3M"), [], profile(tier=2))
        self.assertEqual(names(r), ["kyc", "restricted_currency", "agent_veto", "credit", "data_conflict",
                                    "agent_disagreement", "four_eyes", "auto_quote", "negotiate"])
        r = evaluate(rfq(notional=5, tenor="SPOT"), [], profile(tier=1))
        self.assertEqual(names(r)[-1], "auto_quote")


class Skew(unittest.TestCase):
    def test_parsing(self):
        self.assertEqual(parse_skew([C("trader", reason="SKEW:+0.4 axed to sell EUR")]), 0.4)
        self.assertEqual(parse_skew([C("trader", reason="SKEW:-0.3 long already")]), -0.3)
        self.assertEqual(parse_skew([C("trader", reason="SKEW: 0.25")]), 0.25)
        self.assertEqual(parse_skew([C("revenue", reason="SKEW:+1")]), 0.0)    # only the trader
        self.assertEqual(parse_skew([C("trader", reason="no axe")]), 0.0)

    def test_skew_reaches_pricing_but_not_reasons(self):
        cs = [C("trader", floor=0.3, reason="SKEW:+0.4 axed to sell EUR")]
        r = evaluate(rfq(notional=5, tenor="SPOT"), cs, profile(tier=1))
        self.assertEqual(r.skew, 0.4)
        self.assertEqual(r.breakdown.skew, 0.4)
        self.assertNotIn("SKEW", " ".join(r.decision.reasons))
        self.assertNotIn("axed", " ".join(r.decision.reasons))

    def test_vetoing_trader_skew_text_hidden(self):
        r = evaluate(rfq(), [C("trader", veto=True, reason="SKEW:+0.4 axed")], profile())
        self.assertNotIn("SKEW", " ".join(r.decision.reasons))


class DemoScenarios(unittest.TestCase):
    """Fake agents + data/clients.json behave as data/scenarios.json describes."""

    def run_case(self, client, pair, side, notional, tenor):
        clients = json.loads((DATA_DIR / "clients.json").read_text())
        r = rfq(pair=pair, side=side, notional=notional, tenor=tenor, client=client)
        return evaluate(r, fake_interface.get_constraints(r), clients.get(client))

    def test_scenarios(self):
        cases = [
            (("valtera", "EURUSD", "buy", 5, "SPOT"), S.AUTO_QUOTE),       # 1 auto-quote
            (("brightmoor", "EURUSD", "buy", 25, "3M"), S.NEGOTIATING),    # 2 and 6
            (("quillon", "GBPUSD", "sell", 50, "1Y"), S.BLOCKED),          # 4 credit
            (("quillon", "USDJPY", "buy", 5, "1M"), S.SALES_DECIDES),      # 5 data conflict
        ]
        for args, status in cases:
            self.assertEqual(self.run_case(*args).decision.status, status, args)


if __name__ == "__main__":
    unittest.main()
