"""Run from desk/:  python -m unittest discover tests -v"""
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import isolation  # noqa: E402,F401  (must come before engine/ imports)

from engine import conflicts as K  # noqa: E402
from engine.arbiter import evaluate  # noqa: E402
from shared.contracts import RFQ, Constraint, DecisionStatus as S  # noqa: E402

T0 = datetime(2026, 12, 5, 10, 0, 0, tzinfo=timezone.utc)
TIER_FACTS = "CONFLICT: tier tier1 (note 2026-01-10) vs tier3 (note 2026-11-15)"


def rfq(notional=25.0, tenor="3M", client="brightmoor", pair="EURUSD", side="buy"):
    return RFQ(id="r1", client=client, pair=pair, side=side, notional=notional, tenor=tenor, raw_text="")


def C(agent, floor=None, target=None, reason="ok", veto=False):
    return Constraint(agent=agent, floor=floor, target=target, reason=reason, veto=veto)


def profile(tier=2, **kw):
    return {"name": "Brightmoor Logistics", "status": "active", "tier": tier,
            "credit_limit": 1000.0, "credit_used": 0.0, **kw}


COMMERCIAL = [C("relationship", target=0.4, reason="must win this client"),
              C("revenue", floor=0.6, reason="desk budget"), C("trader", floor=0.3)]
DATA = [C("relationship", reason=TIER_FACTS)]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        p = mock.patch.object(K, "PREFERENCES_PATH", Path(self.tmp.name) / "prefs.json")
        p.start()
        self.addCleanup(p.stop)
        r = mock.patch.object(K, "record_sales_decision")
        self.record = r.start()
        self.addCleanup(r.stop)


class Detection(Base):
    def test_commercial(self):
        c = K.build_conflict(rfq(), COMMERCIAL, now=T0)
        self.assertEqual((c.kind, c.conflict_type), ("commercial", "margin:relationship_vs_revenue"))
        self.assertEqual(c.agents_involved, ["relationship", "revenue"])
        self.assertEqual(c.details["agents"]["revenue"], {"floor": 0.6, "target": None})
        self.assertEqual((c.notional, c.tenor, c.status), (25.0, "3M", "open"))

    def test_no_conflict_when_zone_not_empty(self):
        self.assertIsNone(K.build_conflict(rfq(), [C("revenue", floor=0.4), C("relationship", target=0.6)]))

    def test_data(self):
        c = K.build_conflict(rfq(), DATA)
        self.assertEqual((c.kind, c.conflict_type), ("data", "data:tier"))
        self.assertEqual(c.details["facts"]["newer"], {"value": "tier3", "date": "2026-11-15"})
        self.assertEqual(c.details["facts"]["older"], {"value": "tier1", "date": "2026-01-10"})

    def test_risk_by_agent_and_by_keyword(self):
        cases = [
            [C("risk", floor=1.0), C("relationship", target=0.4)],                 # commercial with risk
            [C("risk", reason="CONFLICT: rating A (note 2026-01-01) vs B (note 2026-06-01)")],
            [C("relationship", reason="CONFLICT: limit 5m (note 2026-01-01) vs 2m (note 2026-06-01)")],
            [C("relationship", reason="CONFLICT: status ok but KYC review open")],
            [C("trader", reason="CONFLICT: desk sanction list mismatch")],
        ]
        types = [K.build_conflict(rfq(), cs).conflict_type for cs in cases]
        self.assertEqual(types, ["risk:margin", "risk:rating", "risk:limit", "risk:status", "risk:desk"])
        for cs in cases:
            self.assertEqual(K.build_conflict(rfq(), cs).kind, "risk")


class RiskConflicts(Base):
    def test_blocked_not_resolvable_not_stored(self):
        cs = [C("risk", floor=1.0, reason="exposure concentration"), C("relationship", target=0.4)]
        r = evaluate(rfq(), cs, profile())
        self.assertEqual(r.decision.status, S.BLOCKED)
        self.assertEqual(r.decision.reasons[0], "Pending risk review")
        self.assertEqual(r.conflict.status, "blocked")
        with self.assertRaises(ValueError):
            K.resolve(r.conflict, "relationship_first", decided_by="sales.anna")
        self.assertEqual(K.list_preferences(), [])
        self.record.assert_not_called()

    def test_data_risk_blocked(self):
        r = evaluate(rfq(), [C("relationship", reason="CONFLICT: credit line 5m vs 2m")], profile())
        self.assertEqual((r.decision.status, r.decision.reasons[0]), (S.BLOCKED, "Pending risk review"))


class Choices(Base):
    def test_commercial_choices(self):
        c = K.build_conflict(rfq(), COMMERCIAL)
        # floors: revenue 0.6, trader 0.3 ; lowest target 0.4
        self.assertEqual(K.range_for_choice(c, "relationship_first"), (0.3, 0.4))
        self.assertEqual(K.range_for_choice(c, "margin_first"), (0.6, 0.6))
        self.assertEqual(K.range_for_choice(c, "custom", 0.45, 0.7), (0.45, 0.7))

    def test_relationship_first_capped_at_lowest_target(self):
        c = K.build_conflict(rfq(), [C("relationship", target=0.4), C("revenue", floor=0.6)])
        self.assertEqual(K.range_for_choice(c, "relationship_first"), (0.4, 0.4))

    def test_data_choices(self):
        c = K.build_conflict(rfq(), DATA)
        self.assertEqual(K.range_for_choice(c, "use_newer"), (1.0, 2.5))    # tier 3
        self.assertEqual(K.range_for_choice(c, "use_older"), (0.2, 0.8))    # tier 1
        self.assertEqual(K.range_for_choice(c, "custom", 0.5, 1.0), (0.5, 1.0))

    def test_hard_limits(self):
        c = K.build_conflict(rfq(), COMMERCIAL)
        with self.assertRaises(ValueError):
            K.range_for_choice(c, "custom", 0.05, 0.5)        # floor below 0.1
        with self.assertRaises(ValueError):
            K.range_for_choice(c, "custom", 0.8, 0.5)         # target below floor
        tiny = K.build_conflict(rfq(), [C("relationship", target=0.02), C("revenue", floor=0.6)])
        self.assertEqual(K.range_for_choice(tiny, "relationship_first"), (0.1, 0.1))

    def test_choice_must_match_kind(self):
        with self.assertRaises(ValueError):
            K.range_for_choice(K.build_conflict(rfq(), COMMERCIAL), "use_newer")
        with self.assertRaises(ValueError):
            K.range_for_choice(K.build_conflict(rfq(), DATA), "margin_first")
        unparsed = K.build_conflict(rfq(), [C("relationship", reason="CONFLICT: tier says 1 and 3")])
        with self.assertRaises(ValueError):
            K.range_for_choice(unparsed, "use_newer")


class ResolveAndStore(Base):
    def test_resolve_stores_and_tells_memory(self):
        c = K.build_conflict(rfq(), COMMERCIAL, now=T0)
        rng = K.resolve(c, "relationship_first", decided_by="sales.anna", now=T0)
        self.assertEqual(rng, (0.3, 0.4))
        self.assertEqual(c.status, "resolved")
        self.record.assert_called_once_with("brightmoor", "margin:relationship_vs_revenue", "relationship_first")
        stored = json.loads(K.PREFERENCES_PATH.read_text())          # survives a restart
        self.assertEqual(len(stored), 1)
        p = K.list_preferences()[0]
        self.assertEqual((p.choice, p.decided_by, p.notional_at_decision, p.tenor_at_decision),
                         ("relationship_first", "sales.anna", 25.0, "3M"))
        self.assertEqual(p.expires_at, T0 + timedelta(days=30))

    def test_newer_decision_replaces_older(self):
        c = K.build_conflict(rfq(), COMMERCIAL)
        K.resolve(c, "relationship_first", "a", now=T0)
        K.resolve(c, "margin_first", "b", now=T0 + timedelta(hours=1))
        self.assertEqual([p.choice for p in K.list_preferences()], ["margin_first"])

    def test_custom_range_stored(self):
        K.resolve(K.build_conflict(rfq(), COMMERCIAL), "custom", "a", floor=0.45, target=0.7, now=T0)
        p = K.list_preferences()[0]
        self.assertEqual((p.floor, p.target), (0.45, 0.7))


class FindPreference(Base):
    def setUp(self):
        super().setUp()
        K.resolve(K.build_conflict(rfq(notional=25, tenor="1M"), COMMERCIAL), "relationship_first",
                  "sales.anna", now=T0)
        self.key = "margin:relationship_vs_revenue"

    def find(self, client="brightmoor", key=None, notional=25, tenor="1M", now=T0 + timedelta(days=1)):
        return K.find_preference_with_reason(client, key or self.key, notional, tenor, now)

    def test_applies(self):
        p, why = self.find()
        self.assertIsNotNone(p)
        self.assertEqual(why, "Applied sales preference 'relationship_first' decided by sales.anna on 2026-12-05")

    def test_other_client_or_type(self):
        self.assertIsNone(self.find(client="valtera")[0])
        self.assertIsNone(self.find(key="margin:revenue_vs_trader")[0])

    def test_expired(self):
        p, why = self.find(now=T0 + timedelta(days=30))
        self.assertIsNone(p)
        self.assertIn("expired", why)

    def test_revoked(self):
        self.assertTrue(K.revoke_preference("brightmoor", self.key, by="head.of.sales"))
        p, why = self.find()
        self.assertIsNone(p)
        self.assertEqual(why, "Stored preference not applied: revoked by head.of.sales")
        self.assertTrue(K.list_preferences()[0].revoked)

    def test_materiality_notional(self):
        self.assertIsNotNone(self.find(notional=50)[0])            # exactly 2x
        p, why = self.find(notional=80)
        self.assertIsNone(p)
        self.assertEqual(why, "Stored preference not applied: notional 80m is more than 2x the 25m decided on")

    def test_materiality_tenor(self):
        self.assertIsNotNone(self.find(tenor="3M")[0])             # 1 step beyond 1M
        self.assertIsNotNone(self.find(tenor="SPOT")[0])           # shorter is fine
        p, why = self.find(tenor="1Y")
        self.assertIsNone(p)
        self.assertIn("tenor 1Y", why)

    def test_never_for_risk(self):
        self.assertIsNone(K.find_preference("brightmoor", "risk:margin", 25, "1M", T0))


class ArbiterHook(Base):
    def test_preference_applied_on_next_rfq(self):
        first = evaluate(rfq(), COMMERCIAL, profile())
        self.assertEqual(first.decision.status, S.SALES_DECIDES)
        self.assertIn("not applied: no stored preference", first.checks[-1].detail)
        K.resolve(first.conflict, "relationship_first", decided_by="sales.anna")

        second = evaluate(rfq(), COMMERCIAL, profile())
        self.assertEqual(second.decision.status, S.NEGOTIATING)
        self.assertEqual((second.floor, second.target), (0.3, 0.4))
        self.assertTrue(second.decision.reasons[0].startswith("Applied sales preference 'relationship_first' "
                                                              "decided by sales.anna on "))
        self.assertEqual(second.conflict.status, "auto_resolved")
        pref_check = next(c for c in second.checks if c.name == "sales_preference")
        self.assertTrue(pref_check.passed)
        self.assertEqual(K.list_preferences()[0].times_applied, 1)
        self.assertEqual([c.name for c in second.checks][-3:], ["four_eyes", "auto_quote", "negotiate"])

    def test_data_preference_applied(self):
        K.resolve(K.build_conflict(rfq(), DATA), "use_newer", decided_by="sales.anna")
        r = evaluate(rfq(), DATA, profile())
        self.assertEqual((r.decision.status, r.floor, r.target), (S.NEGOTIATING, 1.0, 2.5))

    def test_not_applied_escalates_with_reason(self):
        K.resolve(K.build_conflict(rfq(), COMMERCIAL), "relationship_first", decided_by="sales.anna")
        r = evaluate(rfq(notional=80), COMMERCIAL, profile())
        self.assertEqual(r.decision.status, S.SALES_DECIDES)
        self.assertIn("Stored preference not applied: notional 80m is more than 2x the 25m decided on",
                      r.decision.reasons)
        self.assertFalse(next(c for c in r.checks if c.name == "sales_preference").passed)

    def test_preference_never_skips_earlier_checks(self):
        K.resolve(K.build_conflict(rfq(), COMMERCIAL), "relationship_first", decided_by="sales.anna")
        r = evaluate(rfq(), COMMERCIAL, profile(credit_limit=1.0, credit_used=0.9))
        self.assertEqual(r.decision.status, S.BLOCKED)
        self.assertEqual([c.name for c in r.checks][-1], "credit")
        r = evaluate(rfq(), COMMERCIAL + [C("risk", veto=True, reason="compliance alert")], profile())
        self.assertEqual(r.decision.reasons, ["risk: compliance alert"])
        self.assertEqual(K.list_preferences()[0].times_applied, 0)

    def test_preference_still_goes_through_four_eyes(self):
        K.resolve(K.build_conflict(rfq(notional=40), COMMERCIAL), "relationship_first", decided_by="sales.anna")
        r = evaluate(rfq(notional=60), COMMERCIAL, profile())
        self.assertEqual(r.decision.status, S.TRADER_APPROVAL)


class Resume(Base):
    def test_resume_starts_negotiation_with_new_range(self):
        prof = profile()
        r1 = evaluate(rfq(), COMMERCIAL, prof)
        floor, target = K.resolve(r1.conflict, "margin_first", decided_by="sales.anna")
        with mock.patch("engine.negotiation.record_outcome"):
            result, neg = K.resume_after_decision(rfq(), r1, floor, target, prof, now=T0)
        self.assertEqual(result.decision.status, S.NEGOTIATING)
        self.assertEqual((neg.floor, neg.target, neg.current_margin), (0.6, 0.6, 0.6))
        self.assertEqual(neg.round, 0)
        self.assertIn("sales_decision", [c.name for c in result.checks])

    def test_resume_needs_trader_for_large_tickets(self):
        prof = profile()
        r1 = evaluate(rfq(notional=60), COMMERCIAL, prof)
        floor, target = K.resolve(r1.conflict, "relationship_first", decided_by="sales.anna")
        result, neg = K.resume_after_decision(rfq(notional=60), r1, floor, target, prof, now=T0)
        self.assertEqual(result.decision.status, S.TRADER_APPROVAL)
        self.assertIsNone(neg)


if __name__ == "__main__":
    unittest.main()
