"""Run from desk/:  python -m unittest discover tests -v"""
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import isolation  # noqa: E402,F401  (must come before engine/ imports)

from engine import audit  # noqa: E402
from engine import conflicts as K  # noqa: E402
from engine import negotiation as N  # noqa: E402
from engine.arbiter import evaluate  # noqa: E402
from shared.contracts import RFQ, Constraint  # noqa: E402

T0 = datetime(2026, 12, 5, 10, 0, 0, tzinfo=timezone.utc)


class FakeCollection:
    def __init__(self):
        self.docs = []

    def insert_one(self, doc):
        doc["_id"] = len(self.docs)
        self.docs.append(doc)

    def find(self, query, projection=None):
        out = []
        for d in self.docs:
            if "rfq_id" in query and d.get("rfq_id") != query["rfq_id"]:
                continue
            if "kind" in query and d.get("kind") not in query["kind"]["$in"]:
                continue
            out.append({k: v for k, v in d.items() if k != "_id"})
        return out

    def find_one(self, query):
        return next((d for d in self.docs if all(d.get(k) == v for k, v in query.items())), None)

    def update_one(self, query, update, upsert=False):
        if not self.find_one(query):
            self.docs.append(dict(update["$set"]))

    def delete_many(self, query):
        self.docs.clear()

    def create_index(self, key):
        pass


class FakeDB(dict):
    def __missing__(self, name):
        self[name] = FakeCollection()
        return self[name]

    def command(self, name):
        return {"ok": 1}


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        for name, value in {"AUDIT_FALLBACK_PATH": self.dir / "audit.jsonl",
                            "FEEDBACK_FALLBACK_PATH": self.dir / "feedback.json"}.items():
            p = mock.patch.object(audit, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(K, "PREFERENCES_PATH", self.dir / "prefs.json")
        p.start()
        self.addCleanup(p.stop)
        audit.reset_backend()
        self.addCleanup(audit.reset_backend)
        self.out = io.StringIO()
        r = redirect_stdout(self.out)
        r.__enter__()
        self.addCleanup(r.__exit__, None, None, None)

    def use_fake_mongo(self):
        db = FakeDB()
        p = mock.patch.object(audit, "get_client", return_value={audit.DB_NAME: db})
        p.start()
        self.addCleanup(p.stop)
        return db


class WriteAndRead(Base):
    def test_log_event_and_timeline(self):
        audit.log_event("message_received", "r1", "client", {"text": "25m EURUSD 3M"}, "Client asks", client="acme")
        audit.log_event("decision", "r1", "system", {"status": "NEGOTIATING"}, "Arbiter: NEGOTIATING")
        audit.log_event("decision", "r2", "system", {}, "other rfq")
        tl = audit.get_timeline("r1")
        self.assertEqual([e["kind"] for e in tl], ["message_received", "decision"])   # oldest first
        e = tl[0]
        self.assertEqual((e["rfq_id"], e["client"], e["actor"], e["summary"]), ("r1", "acme", "client", "Client asks"))
        self.assertTrue(e["ts"].endswith("+00:00"))

    def test_get_events_newest_first_filter_limit(self):
        for i in range(5):
            audit.log_event("offer", "r1", "system", {"i": i}, f"offer {i}")
        audit.log_event("guardrail", "r1", "system", {}, "suspect")
        self.assertEqual(audit.get_events()[0]["kind"], "guardrail")
        self.assertEqual([e["payload"]["i"] for e in audit.get_events(kinds=["offer"], limit=2)], [4, 3])

    def test_payload_made_json_safe(self):
        c = Constraint(agent="trader", floor=0.3, reason="SKEW:+0.4")
        audit.log_event("constraints", "r1", "system", {"c": [c], "at": T0, "obj": object()}, "x")
        p = audit.get_timeline("r1")[0]["payload"]
        self.assertEqual(p["c"][0]["floor"], 0.3)
        self.assertEqual(p["at"], T0.isoformat())
        self.assertIsInstance(p["obj"], str)

    def test_append_only_api(self):
        public = {n for n in dir(audit) if not n.startswith("_")}
        self.assertFalse({n for n in public if any(w in n for w in ("update", "delete", "remove", "edit"))})


class Fallback(Base):
    def test_no_uri_falls_back_and_warns_once(self):
        audit.log_event("offer", "r1", "system", {}, "a")
        audit.log_event("offer", "r1", "system", {}, "b")
        self.assertEqual(len(audit.AUDIT_FALLBACK_PATH.read_text().splitlines()), 2)
        self.assertEqual(self.out.getvalue().count("MongoDB unavailable"), 1)

    def test_insert_error_never_raises(self):
        db = self.use_fake_mongo()
        db[audit.AUDIT_COLLECTION].insert_one = mock.Mock(side_effect=RuntimeError("network down"))
        audit.log_event("offer", "r1", "system", {}, "a")          # must not raise
        self.assertEqual(len(audit.get_timeline("r1")), 1)        # landed in the file

    def test_unreachable_mongo(self):
        with mock.patch.object(audit, "get_client", side_effect=RuntimeError("timeout")):
            audit.log_event("offer", "r1", "system", {}, "a")
        self.assertTrue(audit.AUDIT_FALLBACK_PATH.exists())

    def test_reads_merge_mongo_and_file(self):
        audit.log_event("offer", "r1", "system", {}, "from file")  # no URI yet -> file
        audit.reset_backend()
        db = self.use_fake_mongo()
        audit.log_event("outcome", "r1", "system", {}, "from mongo")
        self.assertEqual(len(db[audit.AUDIT_COLLECTION].docs), 1)
        self.assertEqual([e["summary"] for e in audit.get_timeline("r1")], ["from file", "from mongo"])


class FeedbackRequests(Base):
    def test_file(self):
        self.assertFalse(audit.has_feedback_request("acme", T0.date()))
        audit.mark_feedback_request("acme", T0.date())
        self.assertTrue(audit.has_feedback_request("acme", "2026-12-05"))
        self.assertFalse(audit.has_feedback_request("acme", "2026-12-06"))
        self.assertEqual(json.loads(audit.FEEDBACK_FALLBACK_PATH.read_text()), {"acme": ["2026-12-05"]})

    def test_mongo(self):
        self.use_fake_mongo()
        audit.mark_feedback_request("acme", T0.date())
        self.assertTrue(audit.has_feedback_request("acme", T0.date()))
        self.assertFalse(audit.FEEDBACK_FALLBACK_PATH.exists())


class Wiring(Base):
    def test_one_negotiation_is_traceable(self):
        r = RFQ(id="w1", client="brightmoor", pair="EURUSD", side="buy", notional=25, tenor="3M", raw_text="")
        prof = {"name": "B", "status": "active", "tier": 2, "credit_limit": 100.0, "credit_used": 0.0}
        cs = [Constraint(agent="trader", floor=0.5, reason="SKEW:+0.4 axed"), Constraint(agent="relationship", target=1.5, reason="ok")]
        res = evaluate(r, cs, prof)
        with mock.patch.object(N, "record_outcome"):
            neg = N.start(r, res, prof, now=T0)
            neg, _ = N.on_client_message(neg, "what's your axe?", now=T0)
            neg, _ = N.on_client_message(neg, "2 pips better", now=T0)       # below floor -> trader
            N.trader_decision(neg, True, now=T0, decided_by="tom")
        kinds = [e["kind"] for e in audit.get_timeline("w1")]
        self.assertEqual(kinds, ["constraints", "checks", "decision", "offer", "client_reply", "guardrail",
                                 "offer", "client_reply", "trader_action", "outcome"])
        events = audit.get_timeline("w1")
        self.assertEqual(events[2]["summary"], "Arbiter: NEGOTIATING, range 0.5-1.5 pips")
        self.assertEqual(events[8]["actor"], "trader:tom")
        self.assertEqual(events[2]["payload"]["skew"], 0.4)                  # internal data kept in the audit

    def test_conflict_and_sales_actions(self):
        r = RFQ(id="w2", client="brightmoor", pair="EURUSD", side="buy", notional=25, tenor="3M", raw_text="")
        prof = {"name": "B", "status": "active", "tier": 2, "credit_limit": 100.0, "credit_used": 0.0}
        cs = [Constraint(agent="relationship", target=0.4, reason="win"), Constraint(agent="revenue", floor=0.6, reason="budget")]
        with mock.patch.object(K, "record_sales_decision"):
            res = evaluate(r, cs, prof)
            K.resolve(res.conflict, "relationship_first", decided_by="anna")
            evaluate(r, cs, prof)
            K.revoke_preference("brightmoor", "margin:relationship_vs_revenue", by="anna")
        kinds = [e["kind"] for e in audit.get_events(kinds=["conflict", "preference_applied", "sales_action"])]
        self.assertEqual(sorted(kinds), ["conflict", "conflict", "preference_applied", "sales_action", "sales_action"])
        actions = audit.get_events(kinds=["sales_action"])
        self.assertEqual({e["actor"] for e in actions}, {"sales:anna"})
        self.assertEqual({e["payload"]["action"] for e in actions}, {"resolve", "revoke"})

    def test_feedback_flag_persisted_through_audit(self):
        r = RFQ(id="w3", client="valtera", pair="EURUSD", side="buy", notional=25, tenor="3M", raw_text="")
        prof = {"name": "V", "status": "active", "tier": 1, "credit_limit": 100.0, "credit_used": 0.0}
        with mock.patch.object(N, "record_outcome"):
            neg = N.start(r, evaluate(r, [], prof), prof, now=T0)
            neg, reply = N.on_client_message(neg, "pass", now=T0)
            N.on_client_message(neg, "you were 2 pips off", now=T0)
        self.assertIn("were we close", reply)
        self.assertTrue(audit.has_feedback_request("valtera", T0.date()))
        fb = audit.get_events(rfq_id="w3", kinds=["feedback"])[0]
        self.assertEqual((fb["payload"]["category"], fb["payload"]["pips"]), ("price_gap", 2.0))


if __name__ == "__main__":
    unittest.main()
