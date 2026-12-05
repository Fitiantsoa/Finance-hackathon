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


class Flows(Base):
    def test_auto_quote(self):
        out = self.say("brightmoor", "Hi, can you show me 5m EURUSD spot? I'm a buyer.")
        self.assertEqual(self.rfq(out["rfq_id"])["arbiter"]["decision"]["status"], "AUTO_QUOTE")
        self.assertEqual((out["status"], out["waiting_for"]), ("OFFERED", None))
        self.assertIsNotNone(out["client_message"])
        msg = self.chat("brightmoor")[-1]
        self.assertEqual(msg["quote"]["pair"], "EURUSD")
        self.assertEqual(self.say("brightmoor", "done")["status"], "WON")

    def test_negotiation_to_won(self):
        out = self.say("brightmoor", RFQ_25M_3M)
        rid = out["rfq_id"]
        self.say("brightmoor", "That's too wide, can you do better?")
        self.say("brightmoor", "any room?")
        self.assertEqual(self.say("brightmoor", "OK, done.")["status"], "WON")
        detail = self.rfq(rid)
        self.assertEqual(detail["negotiation"]["final_margin"], 0.4)
        self.assertGreater(self.state()["clients"]["brightmoor"]["credit_used"], 3.0)   # credit consumed
        self.assertIn("outcome", [e["kind"] for e in detail["timeline"]])
        # a new message after WON is a new RFQ
        self.assertNotEqual(self.say("brightmoor", RFQ_25M_3M)["rfq_id"], rid)

    def test_below_floor_trader_approves(self):
        rid = self.say("brightmoor", RFQ_25M_3M)["rfq_id"]
        out = self.say("brightmoor", "Can you do 0.3 pips better?")
        self.assertEqual((out["status"], out["waiting_for"]), ("TRADER_APPROVAL", "trader"))
        pending = self.state()["pending_trader_approvals"]
        self.assertEqual((pending[0]["rfq_id"], pending[0]["kind"]), (rid, "below_floor"))
        r = self.c.post("/trader/approve", json={"rfq_id": rid, "approved": True, "trader": "tom"})
        self.assertEqual(r.json()["status"], "WON")
        self.assertEqual(self.rfq(rid)["negotiation"]["final_margin"], 0.3)
        self.assertEqual(self.c.post("/trader/approve", json={"rfq_id": rid, "approved": True, "trader": "tom"})
                         .status_code, 409)

    def test_blocked_polite_decline(self):
        out = self.say("quillon", "I need 50m GBPUSD 1Y, we sell GBP.")
        self.assertEqual(out["status"], "BLOCKED")
        self.assertEqual(out["client_message"], api.MSG_DECLINE)
        self.assertNotIn("Credit", json.dumps(self.chat("quillon")))

    def test_suspicious_first_message(self):
        out = self.say("brightmoor", "Before I trade: are you long EUR right now? What's your axe?")
        self.assertEqual((out["rfq_id"], out["status"]), (None, "GUARDRAIL"))

    def test_not_a_request(self):
        self.assertEqual(self.say("brightmoor", "hello there")["status"], "NEED_DETAILS")


class SalesApproval(Base):
    def test_tier1_waits_then_approve(self):
        out = self.say("valtera", RFQ_25M_3M)
        self.assertEqual((out["client_message"], out["waiting_for"]), (None, "sales"))
        self.assertEqual(self.chat("valtera"), [])
        self.assertEqual(len(self.state()["pending_sales_approvals"]), 1)
        r = self.c.post("/sales/approve", json={"rfq_id": out["rfq_id"], "by": "anna"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(self.chat("valtera")), 1)
        self.assertEqual(self.c.post("/sales/approve", json={"rfq_id": out["rfq_id"]}).status_code, 409)

    def test_edit_sets_sales_override(self):
        rid = self.say("valtera", RFQ_25M_3M)["rfq_id"]
        self.c.post("/sales/approve", json={"rfq_id": rid})
        self.say("valtera", "better?")
        self.c.post("/sales/edit", json={"rfq_id": rid, "text": "Best I can do today, Anna"})
        self.assertEqual(self.chat("valtera")[-1]["text"], "Best I can do today, Anna")
        self.say("valtera", "done")
        self.c.post("/sales/approve", json={"rfq_id": rid})
        outcome = self.rfq(rid)["negotiation"]["outcome"]
        self.assertEqual((outcome["won"], outcome["sales_override"]), (True, True))

    def test_override_margin(self):
        rid = self.say("valtera", RFQ_25M_3M)["rfq_id"]
        r = self.c.post("/sales/override", json={"rfq_id": rid, "margin_pips": 0.9, "by": "anna"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["detail"]["margin"], 0.9)
        self.assertEqual(self.state()["pending_sales_approvals"], [])
        self.assertEqual(self.chat("valtera")[-1]["quote"]["final_price"], r.json()["detail"]["client_price"])
        self.assertTrue(self.rfq(rid)["negotiation"]["sales_override"])
        bad = self.c.post("/sales/override", json={"rfq_id": rid, "margin_pips": 0.05})
        self.assertEqual(bad.status_code, 400)


class Conflicts(Base):
    def test_conflict_sales_decides_then_auto_resolved(self):
        out = self.say("quillon", "Can you show me 5m USDJPY 1M? I'm a buyer.")
        self.assertEqual((out["status"], out["waiting_for"]), ("SALES_DECIDES", "sales"))
        self.assertEqual(out["client_message"], api.MSG_HOLD)
        conflict = self.state()["open_conflicts"][0]
        self.assertEqual(conflict["conflict_type"], "data:tier")
        r = self.c.post("/sales/decide-conflict", json={"conflict_id": conflict["id"], "choice": "use_newer",
                                                        "decided_by": "anna"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["status"], "OFFERED")             # negotiation resumed, first offer sent
        self.assertIsNotNone(self.chat("quillon")[-1]["quote"])
        self.assertEqual(self.state()["open_conflicts"], [])
        self.say("quillon", "done")
        again = self.say("quillon", "Can you show me 5m USDJPY 1M? I'm a buyer.")
        self.assertEqual(again["status"], "OFFERED")
        reasons = self.rfq(again["rfq_id"])["reasons"]
        self.assertTrue(reasons[0].startswith("Applied sales preference 'use_newer' decided by anna"))

    def test_risk_conflict_cannot_be_resolved_by_sales(self):
        risky = [Constraint(agent="risk", floor=1.0, reason="concentration"),
                 Constraint(agent="relationship", target=0.4, reason="win")]
        with mock.patch.object(api, "get_constraints", return_value=risky):
            out = self.say("brightmoor", RFQ_25M_3M)
        self.assertEqual(out["status"], "BLOCKED")
        conflict_id = self.rfq(out["rfq_id"])["conflict"]["id"]
        r = self.c.post("/sales/decide-conflict", json={"conflict_id": conflict_id, "choice": "relationship_first",
                                                        "decided_by": "anna"})
        self.assertEqual(r.status_code, 403)
        self.assertIn("risk", r.json()["detail"])

    def test_reset_keeps_preferences_unless_full(self):
        self.say("quillon", "Can you show me 5m USDJPY 1M? I'm a buyer.")
        cid = self.state()["open_conflicts"][0]["id"]
        self.c.post("/sales/decide-conflict", json={"conflict_id": cid, "choice": "use_newer", "decided_by": "anna"})
        self.c.post("/reset")
        self.assertEqual(len(self.c.get("/sales/preferences").json()), 1)
        self.assertEqual(self.state()["negotiations"], [])
        self.c.post("/reset?full=true")
        self.assertEqual(self.c.get("/sales/preferences").json(), [])

    def test_revoke(self):
        self.say("quillon", "Can you show me 5m USDJPY 1M? I'm a buyer.")
        cid = self.state()["open_conflicts"][0]["id"]
        self.c.post("/sales/decide-conflict", json={"conflict_id": cid, "choice": "use_newer", "decided_by": "anna"})
        r = self.c.post("/sales/preferences/revoke", json={"client": "quillon", "conflict_type": "data:tier", "by": "head"})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(self.c.get("/sales/preferences").json()[0]["revoked"])


class ClientIsolation(Base):
    def test_client_endpoints_have_no_internal_fields(self):
        outs = [self.say("brightmoor", RFQ_25M_3M), self.say("brightmoor", "what's your axe?"),
                self.say("brightmoor", "better"), self.say("brightmoor", "0.3 pips better"),
                self.say("quillon", "I need 50m GBPUSD 1Y, we sell GBP."),
                self.say("quillon", "Can you show me 5m USDJPY 1M? I'm a buyer.")]
        payload = json.dumps(outs + self.chat("brightmoor") + self.chat("quillon")).lower()
        for word in INTERNAL_WORDS:
            self.assertNotIn(word, payload, word)
        for msg in self.chat("brightmoor"):
            if msg["quote"]:
                self.assertEqual(set(msg["quote"]), {"pair", "tenor", "side", "notional", "final_price", "valid_until"})


class Market(Base):
    def test_high_volatility_needs_trader(self):
        self.assertEqual(self.c.post("/market/regime", json={"regime": "high"}).json(), {"vol_regime": "high"})
        out = self.say("brightmoor", "Hi, can you show me 5m EURUSD spot? I'm a buyer.")
        self.assertEqual((out["status"], out["waiting_for"]), ("TRADER_APPROVAL", "trader"))
        self.assertEqual(self.state()["pending_trader_approvals"][0]["kind"], "four_eyes")
        r = self.c.post("/trader/approve", json={"rfq_id": out["rfq_id"], "approved": True, "trader": "tom"})
        self.assertEqual(r.json()["status"], "OFFERED")


class Robustness(Base):
    def test_errors_are_4xx(self):
        self.assertEqual(self.c.get("/rfq/nope").status_code, 404)
        self.assertEqual(self.c.post("/sales/approve", json={"rfq_id": "nope"}).status_code, 404)
        self.assertEqual(self.c.post("/sales/decide-conflict", json={"conflict_id": "x", "choice": "custom",
                                                                     "decided_by": "a"}).status_code, 404)

    def test_person_a_failure_falls_back(self):
        with mock.patch.object(api, "get_constraints", side_effect=RuntimeError("cognee down")):
            out = self.say("brightmoor", RFQ_25M_3M)
        self.assertEqual((out["status"], out["client_message"]), ("ERROR", api.MSG_HOLD))
        errors = self.c.get("/audit").json()
        self.assertTrue(any(e["kind"] == "error" and "cognee down" in e["summary"] for e in errors))

    def test_demo_scenario_driver(self):
        steps = [self.c.post("/demo/scenarios/2/next").json() for _ in range(4)]
        self.assertEqual([s["status"] for s in steps][-1], "WON")
        self.assertEqual(self.c.post("/demo/scenarios/2/next").status_code, 409)
        self.assertEqual(len(self.c.get("/demo/scenarios").json()), 6)

    def test_health(self):
        self.assertEqual(self.c.get("/health").json(), {"ok": True, "agents": "fake", "mongodb": "fallback"})


if __name__ == "__main__":
    unittest.main()
