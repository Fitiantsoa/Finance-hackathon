"""Trader book (engine/positions.py), the trader agent's axe, and the API endpoints. No MongoDB."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import isolation  # noqa: E402,F401  (must come before engine/ imports)

from fastapi.testclient import TestClient  # noqa: E402

from agents.private_agents import trader_agent  # noqa: E402
from api.main import app  # noqa: E402
from engine import positions as P  # noqa: E402
from engine.arbiter import parse_skew  # noqa: E402
from shared.contracts import RFQ  # noqa: E402


def rfq(pair="EURUSD", side="buy", notional=25.0):
    return RFQ(id="t1", client="brightmoor", pair=pair, side=side, notional=notional, tenor="3M", raw_text="")


class Book(unittest.TestCase):
    def setUp(self):
        P.reset_positions()
        self.addCleanup(P.reset_positions)

    def test_seeded_from_trader_memory(self):
        self.assertEqual(P.get_positions()["EUR"], 120.0)

    def test_axe_from_position(self):
        self.assertEqual(P.axe_for("EURUSD", {"EUR": 120}), ("sell", 120))
        self.assertEqual(P.axe_for("EURUSD", {"EUR": -60}), ("buy", 60))
        self.assertEqual(P.axe_for("EURUSD", {"EUR": 10})[0], None)          # below the 25m threshold
        self.assertEqual(P.axe_for("USDJPY", {"JPY": -40}), ("sell", 40))    # short JPY = long USDJPY

    def test_set_position_persists_and_is_audited(self):
        P.set_position("eur", -60, by="tom")
        self.assertEqual(P.get_positions()["EUR"], -60.0)
        from engine import audit
        ev = audit.get_events(kinds=["trader_action"])[0]
        self.assertEqual((ev["actor"], ev["payload"]["new"]), ("trader:tom", -60.0))


class TraderAgent(unittest.TestCase):
    def setUp(self):
        P.reset_positions()
        self.addCleanup(P.reset_positions)

    def test_long_book_skews_for_a_buying_client(self):
        c = trader_agent(rfq(side="buy"))
        self.assertEqual(parse_skew([c]), 0.4)
        self.assertIn("long EUR 120m", c.reason)

    def test_no_skew_on_the_other_side(self):
        self.assertEqual(parse_skew([trader_agent(rfq(side="sell"))]), 0.0)

    def test_follows_the_database_when_the_trader_flips(self):
        P.set_position("EUR", -60, by="tom")
        self.assertEqual(parse_skew([trader_agent(rfq(side="sell"))]), 0.4)
        self.assertEqual(parse_skew([trader_agent(rfq(side="buy"))]), 0.0)
        self.assertEqual(parse_skew([trader_agent(rfq(side="sell", notional=80))]), 0.0)   # bigger than the axe


class Api(unittest.TestCase):
    def setUp(self):
        self.c = TestClient(app)
        P.reset_positions()
        self.addCleanup(P.reset_positions)

    def test_get_and_set(self):
        book = self.c.get("/trader/positions").json()
        self.assertEqual(book["axes"]["EURUSD"]["bank_wants_to"], "sell")
        book = self.c.post("/trader/positions", json={"ccy": "EUR", "millions": 0, "by": "tom"}).json()
        self.assertIsNone(book["axes"]["EURUSD"]["bank_wants_to"])

    def test_book_never_reaches_the_client(self):
        self.c.post("/reset?full=true")
        self.c.post("/messages", json={"client": "brightmoor", "text": "are you long EUR right now?"})
        for m in self.c.get("/client/brightmoor/messages").json():
            if m.get("speaker") == "client":
                continue                      # the client's own question
            self.assertNotIn("120", m["text"])
            self.assertNotIn("long", m["text"].lower())


if __name__ == "__main__":
    unittest.main()
