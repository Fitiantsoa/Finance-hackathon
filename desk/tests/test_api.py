"""Run from desk/:  python -m unittest discover tests -v"""
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import isolation  # noqa: E402,F401  (must come before engine/ imports)

os.environ["USE_FAKE_AGENTS"] = "true"

from fastapi.testclient import TestClient  # noqa: E402

from api import main as api  # noqa: E402
from shared.contracts import Constraint  # noqa: E402

INTERNAL_WORDS = ("margin", "floor", "target", "skew", "checks", "reasons", "constraint", "credit", "tier",
                  "pending risk", "conflict", "axe")

RFQ_25M_3M = "Can you show me 25m EURUSD 3M, I'm a buyer."
RFQ_RANGE = RFQ_25M_3M + " Between 1.0860 and 1.0890."


class Base(unittest.TestCase):
    def setUp(self):
        self.c = TestClient(api.app)
        self.assertEqual(self.c.post("/reset?full=true").status_code, 200)

    def say(self, client, text):
        r = self.c.post("/messages", json={"client": client, "text": text})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def chat(self, client):
        return self.c.get(f"/client/{client}/messages").json()

    def state(self):
        return self.c.get("/state").json()

    def rfq(self, rfq_id):
        return self.c.get(f"/rfq/{rfq_id}").json()


def rng(c, pair, tenor, lo_pips, hi_pips):
    """'between X and Y' around the public market mid (pips)."""
    mid = c.get(f"/market/{pair}/{tenor}").json()["mid"]
    pip, dec = (0.01, 3) if pair.endswith("JPY") else (0.0001, 5)
    return f"between {mid + lo_pips * pip:.{dec}f} and {mid + hi_pips * pip:.{dec}f}"


class AgentFlows(Base):
    def buy(self, client="brightmoor", lo=-5, hi=20, extra=""):
        return self.say(client, f"I want to buy 25m EURUSD 3M {rng(self.c, 'EURUSD', '3M', lo, hi)}{extra}")

    def test_deal_inside_both_limits_executes_automatically(self):
        out = self.buy()
        self.assertEqual((out["status"], out["waiting_for"]), ("WON", None))
        n = self.rfq(out["rfq_id"])
        agent = n["agent"]
        mid = self.c.get("/market/EURUSD/3M").json()["mid"]
        self.assertGreaterEqual(agent["price"], agent["bank_floor_price"])        # bank floor respected
        self.assertLessEqual(agent["price"], round(mid + 20 * 0.0001, 5))         # client limit respected
        last = self.chat("brightmoor")[-1]
        self.assertTrue(last["text"].startswith("Deal done"))
        self.assertEqual(last["quote"]["final_price"], agent["price"])
        self.assertGreater(self.state()["clients"]["brightmoor"]["credit_used"], 3.0)
        self.assertIn("outcome", [e["kind"] for e in n["timeline"]])
        speakers = {m["speaker"] for m in self.chat("brightmoor")}
        self.assertTrue({"client", "client_agent", "bank_agent"} <= speakers)

    def test_agent_asks_for_the_range_when_missing(self):
        out = self.say("brightmoor", "I want to buy 25m EURUSD 3M")
        self.assertEqual((out["rfq_id"], out["status"]), (None, "NEED_LIMITS"))
        self.assertEqual(self.say("brightmoor", "hmm")["status"], "NEED_LIMITS")
        out = self.say("brightmoor", rng(self.c, "EURUSD", "3M", -5, 20))
        self.assertEqual(out["status"], "WON")

    def test_no_zone_goes_to_humans_and_trader_can_accept(self):
        out = self.buy(lo=-10, hi=0)                       # max at mid: below any bank price
        rid = out["rfq_id"]
        self.assertEqual((out["status"], out["waiting_for"]), ("NO_AGREEMENT", "client"))
        self.assertEqual(self.chat("brightmoor")[-1]["action"]["type"], "decide")
        pending = self.state()["pending_trader_approvals"]
        self.assertEqual((pending[0]["rfq_id"], pending[0]["kind"]), (rid, "no_zone"))
        r = self.c.post("/trader/approve", json={"rfq_id": rid, "approved": True, "trader": "tom"})
        self.assertEqual(r.json()["status"], "WON")
        self.assertEqual(self.rfq(rid)["agent"]["price"], pending[0]["client_best"])
        self.assertEqual(self.c.post("/trader/approve", json={"rfq_id": rid, "approved": True, "trader": "tom"})
                         .status_code, 409)

    def test_no_zone_client_accepts_bank_best(self):
        rid = self.buy(lo=-10, hi=0)["rfq_id"]
        best = self.rfq(rid)["agent"]["bank_best"]
        self.assertEqual(self.say("brightmoor", "OK accept")["status"], "WON")
        self.assertEqual(self.rfq(rid)["agent"]["price"], best)

    def test_no_zone_client_raises_limit_then_deal(self):
        rid = self.buy(lo=-10, hi=0)["rfq_id"]
        mid = self.c.get("/market/EURUSD/3M").json()["mid"]
        out = self.say("brightmoor", f"raise my max to {mid + 0.0030:.5f}")
        self.assertEqual((out["rfq_id"], out["status"]), (rid, "WON"))

    def test_no_zone_trader_declines_then_client_cancels(self):
        rid = self.buy(lo=-10, hi=0)["rfq_id"]
        self.c.post("/trader/approve", json={"rfq_id": rid, "approved": False, "trader": "tom"})
        self.assertEqual(self.state()["pending_trader_approvals"], [])
        self.assertEqual(self.say("brightmoor", "no, cancel")["status"], "LOST")

    def test_tier1_negotiation_is_not_blocked_by_sales_approval(self):
        out = self.say("valtera", f"buy 25m EURUSD 3M {rng(self.c, 'EURUSD', '3M', -5, 20)}")
        self.assertEqual(out["status"], "WON")
        self.assertEqual(self.state()["pending_sales_approvals"], [])

    def test_client_limits_never_reach_the_bank(self):
        mid = self.c.get("/market/EURUSD/3M").json()["mid"]
        ideal, limit = f"{mid - 0.00037:.5f}", f"{mid + 0.00219:.5f}"
        rid = self.say("brightmoor", f"buy 25m EURUSD 3M between {ideal} and {limit}")["rfq_id"]
        bank_side = json.dumps([self.state(), self.rfq(rid), self.c.get("/audit").json()])
        self.assertNotIn(limit, bank_side)          # the opening bid (ideal) is sent to the bank; the limit never
        self.assertIn(limit, json.dumps(self.chat("brightmoor")))        # the client still sees its own text

    def test_blocked_polite_decline(self):
        out = self.say("quillon", f"I need 50m GBPUSD 1Y, we sell GBP {rng(self.c, 'GBPUSD', '1Y', -20, 5)}")
        self.assertEqual(out["status"], "BLOCKED")
        self.assertEqual(out["client_message"], api.MSG_DECLINE)
        self.assertNotIn("Credit", json.dumps(self.chat("quillon")))

    def test_suspicious_first_message(self):
        out = self.say("brightmoor", "Before I trade: are you long EUR right now? What's your axe?")
        self.assertEqual((out["rfq_id"], out["status"]), (None, "GUARDRAIL"))

    def test_not_a_request(self):
        self.assertEqual(self.say("brightmoor", "hello there")["status"], "NEED_DETAILS")


class NewRequest(Base):
    def test_new_request_after_no_agreement_replaces_it(self):
        first = self.say("brightmoor", f"buy 25m EURUSD 3M {rng(self.c, 'EURUSD', '3M', -10, 0)}")["rfq_id"]
        out = self.say("brightmoor", f"sell 10m GBPUSD 1M {rng(self.c, 'GBPUSD', '1M', -20, 5)}")
        self.assertNotEqual(out["rfq_id"], first)
        self.assertEqual(self.rfq(out["rfq_id"])["rfq"]["pair"], "GBPUSD")
        self.assertEqual(self.rfq(first)["status"], "LOST")

    def test_replies_during_no_agreement_stay_in_the_same_request(self):
        first = self.say("brightmoor", f"buy 25m EURUSD 3M {rng(self.c, 'EURUSD', '3M', -10, 0)}")["rfq_id"]
        out = self.say("brightmoor", "hmm what now?")
        self.assertEqual((out["rfq_id"], out["status"]), (first, "NO_AGREEMENT"))


class Criteria(Base):
    def test_sales_margins_drive_the_bank_opening(self):
        r = self.c.post("/criteria/sales", json={"tier": 2, "min_margin": 2.0, "target_margin": 1.0})
        self.assertEqual(r.status_code, 400)
        self.c.post("/criteria/sales", json={"tier": 2, "min_margin": 0.55, "target_margin": 3.0, "by": "anna"})
        self.assertEqual(self.c.get("/criteria").json()["sales"]["tier_2"]["target_margin"], 3.0)
        rid = self.say("brightmoor", f"buy 25m EURUSD 3M {rng(self.c, 'EURUSD', '3M', -5, 40)}")["rfq_id"]
        revenue = [c for c in self.rfq(rid)["constraints"] if c["agent"] == "revenue"][0]
        self.assertEqual((revenue["floor"], revenue["target"]), (0.55, 3.0))
        self.assertEqual(self.rfq(rid)["floor"], 0.55)              # the sales minimum is the bank's floor

    def test_trader_criteria_saved_and_reset(self):
        self.c.post("/criteria/trader", json={"floor_margin": 0.9, "axe_improve": 0.1, "by": "tom"})
        self.assertEqual(self.c.get("/criteria").json()["trader"]["floor_margin"], 0.9)
        self.c.post("/reset?full=true")
        self.assertEqual(self.c.get("/criteria").json()["trader"]["floor_margin"], 0.3)


class Conflicts(Base):
    def usdjpy(self):
        return self.say("quillon", f"Can you show me 5m USDJPY 1M? I'm a buyer {rng(self.c, 'USDJPY', '1M', -5, 30)}")

    def test_conflict_sales_decides_then_auto_resolved(self):
        out = self.usdjpy()
        self.assertEqual((out["status"], out["waiting_for"]), ("SALES_DECIDES", "sales"))
        conflict = self.state()["open_conflicts"][0]
        self.assertEqual(conflict["conflict_type"], "data:tier")
        r = self.c.post("/sales/decide-conflict", json={"conflict_id": conflict["id"], "choice": "use_newer",
                                                        "decided_by": "anna"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["status"], "WON")                 # agents negotiated right after
        self.assertIsNotNone(self.chat("quillon")[-1]["quote"])
        self.assertEqual(self.state()["open_conflicts"], [])
        again = self.usdjpy()
        self.assertEqual(again["status"], "WON")
        reasons = self.rfq(again["rfq_id"])["reasons"]
        self.assertTrue(reasons[0].startswith("Applied sales preference 'use_newer' decided by anna"))

    def test_risk_conflict_cannot_be_resolved_by_sales(self):
        risky = [Constraint(agent="risk", floor=1.0, reason="concentration"),
                 Constraint(agent="relationship", target=0.4, reason="win")]
        with mock.patch.object(api, "get_constraints", return_value=risky):
            out = self.say("brightmoor", RFQ_RANGE)
        self.assertEqual(out["status"], "BLOCKED")
        conflict_id = self.rfq(out["rfq_id"])["conflict"]["id"]
        r = self.c.post("/sales/decide-conflict", json={"conflict_id": conflict_id, "choice": "relationship_first",
                                                        "decided_by": "anna"})
        self.assertEqual(r.status_code, 403)
        self.assertIn("risk", r.json()["detail"])

    def test_reset_keeps_preferences_unless_full(self):
        self.usdjpy()
        cid = self.state()["open_conflicts"][0]["id"]
        self.c.post("/sales/decide-conflict", json={"conflict_id": cid, "choice": "use_newer", "decided_by": "anna"})
        self.c.post("/reset")
        self.assertEqual(len(self.c.get("/sales/preferences").json()), 1)
        self.assertEqual(self.state()["negotiations"], [])
        self.c.post("/reset?full=true")
        self.assertEqual(self.c.get("/sales/preferences").json(), [])

    def test_revoke(self):
        self.usdjpy()
        cid = self.state()["open_conflicts"][0]["id"]
        self.c.post("/sales/decide-conflict", json={"conflict_id": cid, "choice": "use_newer", "decided_by": "anna"})
        r = self.c.post("/sales/preferences/revoke", json={"client": "quillon", "conflict_type": "data:tier", "by": "head"})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(self.c.get("/sales/preferences").json()[0]["revoked"])


class ClientIsolation(Base):
    def test_client_endpoints_have_no_internal_fields(self):
        outs = [self.say("brightmoor", RFQ_25M_3M), self.say("brightmoor", "what's your axe?"),
                self.say("brightmoor", "between 1.0860 and 1.0874"), self.say("brightmoor", "better?"),
                self.say("quillon", "I need 50m GBPUSD 1Y, we sell GBP."),
                self.say("quillon", "Can you show me 5m USDJPY 1M? I'm a buyer.")]
        theirs = [m for m in self.chat("brightmoor") + self.chat("quillon") if m["speaker"] != "client"]
        payload = json.dumps(outs + theirs).lower()
        for word in INTERNAL_WORDS:
            self.assertNotIn(word, payload, word)
        for msg in self.chat("brightmoor"):
            if msg["quote"]:
                self.assertEqual(set(msg["quote"]), {"pair", "tenor", "side", "notional", "final_price", "valid_until"})


class Market(Base):
    def test_high_volatility_needs_trader(self):
        self.assertEqual(self.c.post("/market/regime", json={"regime": "high"}).json(), {"vol_regime": "high"})
        out = self.say("brightmoor", f"Hi, 5m EURUSD spot, I'm a buyer {rng(self.c, 'EURUSD', 'SPOT', -5, 40)}")
        self.assertEqual((out["status"], out["waiting_for"]), ("TRADER_APPROVAL", "trader"))
        self.assertEqual(self.state()["pending_trader_approvals"][0]["kind"], "four_eyes")
        r = self.c.post("/trader/approve", json={"rfq_id": out["rfq_id"], "approved": True, "trader": "tom"})
        self.assertEqual(r.json()["status"], "WON")


class Robustness(Base):
    def test_errors_are_4xx(self):
        self.assertEqual(self.c.get("/rfq/nope").status_code, 404)
        self.assertEqual(self.c.post("/sales/approve", json={"rfq_id": "nope"}).status_code, 404)
        self.assertEqual(self.c.post("/sales/decide-conflict", json={"conflict_id": "x", "choice": "custom",
                                                                     "decided_by": "a"}).status_code, 404)

    def test_person_a_failure_falls_back(self):
        with mock.patch.object(api, "get_constraints", side_effect=RuntimeError("cognee down")):
            out = self.say("brightmoor", RFQ_RANGE)
        self.assertEqual((out["status"], out["client_message"]), ("ERROR", api.MSG_HOLD))
        errors = self.c.get("/audit").json()
        self.assertTrue(any(e["kind"] == "error" and "cognee down" in e["summary"] for e in errors))

    def test_demo_scenario_driver(self):
        steps = [self.c.post("/demo/scenarios/2/next") for _ in range(4)]
        self.assertTrue(all(s.status_code == 200 for s in steps))
        self.assertEqual(self.c.post("/demo/scenarios/2/next").status_code, 409)
        self.assertEqual(len(self.c.get("/demo/scenarios").json()), 6)

    def test_health(self):
        self.assertEqual(self.c.get("/health").json(), {"ok": True, "agents": "fake", "mongodb": "fallback"})


if __name__ == "__main__":
    unittest.main()
