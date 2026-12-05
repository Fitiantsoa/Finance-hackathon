"""FastAPI backend: the client, the salesperson and the trader around the desk. Owner: Person B.

Run from desk/:  uvicorn api.main:app --reload      (docs: http://localhost:8000/docs)

Client endpoints only ever return prices and reply text (pricing.client_view). Internal endpoints
(sales, trader) show everything. State is in memory, one process, guarded by a lock.
"""
from __future__ import annotations

import copy
import json
import os
import re
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from agents import client_agent as CA
from agents import get_constraints, parse_rfq, record_outcome
from engine import agent_negotiation as AN
from engine import audit
from engine import conflicts as K
from engine import criteria as CR
from engine import negotiation as N
from engine import positions as P
from engine.arbiter import ArbiterResult, continue_with_range, credit_exposure, evaluate
from engine.pricing import build_price, client_view
from shared.config import DATA_DIR, settings
from shared.contracts import RFQ, Constraint, DecisionStatus, Outcome

app = FastAPI(title="Agentic Sales-Trader Desk")

# Fixed holding texts the API may send itself (everything else is worded by write_reply).
MSG_DECLINE = "We can't quote this request right now."
MSG_HOLD = "Let me check and come back to you."
MSG_NEED_DETAILS = "Could you tell me the amount, the currency pair and the tenor?"
MSG_GUARDRAIL = "I can't share that, but I'm happy to quote you a specific amount and tenor."


# --- State ----------------------------------------------------------------------------

class Entry:
    """One RFQ: the arbiter's view, the negotiation once started, and what is pending."""

    def __init__(self, rfq: RFQ, constraints: list[Constraint], result: ArbiterResult):
        self.rfq = rfq
        self.constraints = constraints
        self.result = result
        self.negotiation: N.Negotiation | None = None
        self.closed = False                    # blocked, trader-rejected, or finished
        self.limits: CA.Limits | None = None   # CLIENT SIDE ONLY: never in any desk view
        self.agent: dict | None = None         # agent-to-agent negotiation (bank side view)

    @property
    def status(self) -> str:
        if self.agent is not None:
            return self.agent["status"]
        if self.negotiation is not None:
            return self.negotiation.status
        return self.result.decision.status.value

    def active(self) -> bool:
        """Does the client's next message continue this RFQ?"""
        if self.closed:
            return False
        if self.agent is not None:
            return self.agent["status"] in ("NEGOTIATING", "NO_AGREEMENT")
        neg = self.negotiation
        if neg is None:
            return self.status in ("SALES_DECIDES", "TRADER_APPROVAL")
        return neg.status in ("OFFERED", "TRADER_APPROVAL") or (neg.status == "LOST" and neg.awaiting_feedback)


class State:
    def __init__(self):
        self.lock = threading.RLock()
        self.reset()

    def reset(self) -> None:
        self.clients: dict[str, dict] = json.loads((DATA_DIR / "clients.json").read_text())
        self.negotiations: dict[str, Entry] = {}
        self.active_rfq_by_client: dict[str, str] = {}
        self.pending_sales_approvals: dict[str, dict] = {}
        self.open_conflicts: dict[str, str] = {}       # conflict_id -> rfq_id
        self.conflicts: dict[str, str] = {}            # every conflict seen (risk ones too)
        self.outbox: dict[str, list[dict]] = {}
        self.drafts: dict[str, RFQ] = {}               # request waiting for the client's price range
        self.vol_regime = "normal"
        self.scenario_pos: dict[str, int] = {}


S = State()


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def log(kind: str, rfq_id: str | None, actor: str, payload: Any, summary: str, client: str | None = None) -> None:
    audit.log_event(kind, rfq_id, actor, payload, summary, client=client)


def is_tier1(client: str) -> bool:
    return int(S.clients.get(client, {}).get("tier", 0)) == 1


def quote_of(entry: Entry | None) -> dict | None:
    """Client-safe quote attached to a message (client_view only)."""
    neg = entry.negotiation if entry else None
    if neg is None or neg.status not in ("OFFERED", "WON"):
        return None
    view = client_view(neg.breakdown)
    return {**view, "valid_until": view["valid_until"].isoformat()}


def deliver(client: str, rfq_id: str | None, text: str, entry: Entry | None = None) -> str | None:
    """Send to the client, or park it for sales approval (tier-1 clients). Returns the sent text."""
    if not text:
        return None
    msg = {"ts": now_utc().isoformat(), "rfq_id": rfq_id, "text": text, "quote": quote_of(entry)}
    if rfq_id and is_tier1(client):
        if rfq_id in S.pending_sales_approvals:
            log("sales_action", rfq_id, "system", {"replaced": S.pending_sales_approvals[rfq_id]["text"]},
                "Pending reply replaced by a newer one", client)
        S.pending_sales_approvals[rfq_id] = {**msg, "client": client}
        return None
    S.outbox.setdefault(client, []).append(msg)
    return text


def safe(call, fallback, what: str, rfq_id: str | None, client: str | None):
    """Person A's functions must never break the demo."""
    try:
        return call()
    except Exception as exc:
        log("error", rfq_id, "system", {"where": what, "error": str(exc)}, f"{what} failed: {exc}", client)
        return fallback


def waiting_for(entry: Entry | None) -> str | None:
    if entry is None:
        return None
    if entry.agent is not None:
        return "client" if entry.agent["status"] == "NO_AGREEMENT" else None
    if entry.rfq.id in S.pending_sales_approvals or entry.status == "SALES_DECIDES":
        return "sales"
    if entry.status == "TRADER_APPROVAL" and not entry.closed:
        return "trader"
    return None


def get_entry(rfq_id: str) -> Entry:
    entry = S.negotiations.get(rfq_id)
    if entry is None:
        raise HTTPException(404, f"unknown rfq {rfq_id}")
    return entry


def rerecord_override(neg: N.Negotiation) -> None:
    """Sales touched the reply after the outcome was recorded: record it again with sales_override."""
    neg.sales_override = True
    if neg.outcome is not None and not neg.outcome.sales_override:
        neg.outcome = neg.outcome.model_copy(update={"sales_override": True})
        safe(lambda: record_outcome(neg.outcome), None, "record_outcome", neg.rfq.id, neg.rfq.client)


# --- Models ---------------------------------------------------------------------------

class ClientMessage(BaseModel):
    client: str
    text: str


class MessageOut(BaseModel):
    rfq_id: str | None
    status: str
    client_message: str | None
    waiting_for: Literal["sales", "trader", "client"] | None = None


class ClientChatMessage(BaseModel):
    ts: str
    rfq_id: str | None
    text: str
    quote: dict | None = None   # pair, tenor, side, notional, final_price, valid_until only
    speaker: str | None = None  # "client_agent" | "bank_agent" | None (bank desk)
    action: dict | None = None  # {"type": "decide", "bank_best": ...} when the client must choose


class SalesCriteria(BaseModel):
    tier: int = Field(ge=1, le=3)
    min_margin: float = Field(ge=0)
    target_margin: float = Field(ge=0)
    by: str = "sales"


class TraderCriteria(BaseModel):
    floor_margin: float = Field(ge=0)
    axe_improve: float = Field(ge=0)
    by: str = "trader"


class RfqRequest(BaseModel):
    rfq_id: str
    by: str = "sales"


class EditRequest(BaseModel):
    rfq_id: str
    text: str
    by: str = "sales"


class OverrideRequest(BaseModel):
    rfq_id: str
    margin_pips: float
    by: str = "sales"


class ConflictDecision(BaseModel):
    conflict_id: str
    choice: str
    decided_by: str
    floor: float | None = None
    target: float | None = None


class RevokeRequest(BaseModel):
    client: str
    conflict_type: str
    by: str


class TraderDecision(BaseModel):
    rfq_id: str
    approved: bool
    trader: str


class PositionUpdate(BaseModel):
    ccy: str = Field(min_length=3, max_length=3)
    millions: float
    by: str = "trader"


class RegimeRequest(BaseModel):
    regime: Literal["normal", "high"]


class ActionOut(BaseModel):
    rfq_id: str | None = None
    status: str
    sent: str | None = None
    waiting_for: Literal["sales", "trader", "client"] | None = None
    detail: dict = Field(default_factory=dict)


# --- Client ---------------------------------------------------------------------------

NEW_REQUEST_HINT = re.compile(r"\d+(?:\.\d+)?\s*(?:m|mio|mm|million|bn|k)\b.*\b(?:eur|gbp|usd|jpy|cable|fiber|yen)"
                              r"|\b(?:eur|gbp|usd|jpy|cable|fiber|yen)\w*\b.*\d+(?:\.\d+)?\s*(?:m|mio|mm|million|bn|k)\b",
                              re.IGNORECASE)


def is_new_request(entry: Entry, text: str) -> bool:
    """A full request (pair + amount) that differs from the current one, or any full request once the
    current one is lost: the client moved on. Cheap regex first, so negotiation replies never hit the parser."""
    if not NEW_REQUEST_HINT.search(text):
        return False
    try:
        new = parse_rfq(text)
    except Exception:
        return False
    old = entry.rfq
    lost = (entry.negotiation is not None and entry.negotiation.status == "LOST") or (
        entry.agent is not None and entry.agent["status"] in ("LOST", "NO_AGREEMENT"))
    if not lost and N.detect_intent(text).intent in ("ACCEPT", "REJECT", "TRADED_AWAY"):
        return False                     # "OK, done for 25m EURUSD" answers the current price
    return lost or (new.pair, new.notional, new.tenor, new.side) != (old.pair, old.notional, old.tenor, old.side)


def close_replaced(entry: Entry) -> None:
    if entry.agent is not None and entry.agent["status"] not in ("WON", "LOST"):
        entry.agent["status"] = "LOST"
    neg = entry.negotiation
    if neg is not None and neg.status not in ("WON", "LOST"):
        neg.status = "LOST"
    entry.closed = True
    S.pending_sales_approvals.pop(entry.rfq.id, None)
    for cid in [c for c, r in S.open_conflicts.items() if r == entry.rfq.id]:
        S.open_conflicts.pop(cid)
    log("outcome", entry.rfq.id, "system", {"reason": "replaced"}, "Closed: the client sent a new request",
        entry.rfq.client)


STEP_SECONDS = float(os.getenv("NEGOTIATION_STEP_SECONDS", "1.2"))   # pause between rounds (demo pacing)


def say(client: str, rfq_id: str | None, text: str, speaker: str | None = None, quote: dict | None = None,
        action: dict | None = None) -> str:
    S.outbox.setdefault(client, []).append({"ts": now_utc().isoformat(), "rfq_id": rfq_id, "text": text,
                                            "quote": quote, "speaker": speaker, "action": action})
    return text


def fmt(price: float, pair: str) -> str:
    from engine.pricing import price_decimals
    return f"{price:.{price_decimals(pair)}f}"


def market_mid(rfq: RFQ) -> float:
    """Public market level (forward mid) the client agent uses as a reference."""
    return build_price(rfq, 0.0).forward_mid


def sales_constraint(client: str) -> Constraint:
    tier = int(S.clients.get(client, {}).get("tier", 2))
    lo, hi = CR.sales_margins(tier)
    return Constraint(agent="revenue", floor=lo, target=hi, reason=f"sales margins for tier {tier} (criteria)")


def redact(text: str) -> str:
    """What the bank may see of a client message: the client's price limits are masked."""
    return CA.PRICE_RE.sub("[price]", text)


def handle_client_message(client: str, full_text: str) -> MessageOut:
    """full_text stays with the client's agent (and the client's own chat); the bank side gets `text`."""
    text = redact(full_text)
    S.outbox.setdefault(client, []).append({"ts": now_utc().isoformat(), "rfq_id": S.active_rfq_by_client.get(client),
                                            "text": full_text, "quote": None, "speaker": "client", "action": None})
    log("message_received", S.active_rfq_by_client.get(client), "client", {"text": text}, f"{client}: {text}", client)
    rfq_id = S.active_rfq_by_client.get(client)
    entry = S.negotiations.get(rfq_id) if rfq_id else None

    if entry is not None and entry.active() and is_new_request(entry, text):
        close_replaced(entry)
        entry = None
    if entry is not None and entry.active():
        return continue_request(entry, full_text)
    if entry is not None and not entry.closed and entry.status in ("SALES_DECIDES", "TRADER_APPROVAL"):
        if not is_new_request(entry, text):
            msg = say(client, entry.rfq.id, "The desk is checking your request. I'll negotiate as soon as they are "
                      "ready.", "client_agent")
            return MessageOut(rfq_id=entry.rfq.id, status=entry.status, client_message=msg,
                              waiting_for=waiting_for(entry))
        close_replaced(entry)

    draft = S.drafts.get(client)
    if draft is not None and not NEW_REQUEST_HINT.search(text):
        limits = CA.limits_from(full_text, draft.side, market_mid(draft))
        if limits is None:
            msg = say(client, None, CA.ask_limits(draft.side), "client_agent")
            return MessageOut(rfq_id=None, status="NEED_LIMITS", client_message=msg)
        del S.drafts[client]
        return start_request(client, draft, limits)

    if N.detect_intent(text).intent == "SUSPICIOUS":
        log("guardrail", None, "system", {"text": text}, "Suspicious message before any RFQ", client)
        msg = say(client, None, MSG_GUARDRAIL)
        return MessageOut(rfq_id=None, status="GUARDRAIL", client_message=msg)

    parsed = safe(lambda: parse_rfq(text), None, "parse_rfq", None, client)
    if parsed is None:
        msg = say(client, None, "Tell me what you want to trade: amount, currency pair, tenor, buy or sell, and "
                  "your price range (e.g. “buy 25m EURUSD 3M between 1.0870 and 1.0880”).", "client_agent")
        return MessageOut(rfq_id=None, status="NEED_DETAILS", client_message=msg)
    rfq = parsed.model_copy(update={"id": f"rfq-{uuid.uuid4().hex[:8]}", "client": client, "raw_text": text})
    limits = CA.limits_from(full_text, rfq.side, market_mid(rfq))
    if limits is None:
        S.drafts[client] = rfq
        msg = say(client, None, CA.ask_limits(rfq.side), "client_agent")
        return MessageOut(rfq_id=None, status="NEED_LIMITS", client_message=msg)
    return start_request(client, rfq, limits)


def start_request(client: str, rfq: RFQ, limits: CA.Limits) -> MessageOut:
    log("rfq_parsed", rfq.id, "client_agent", rfq, f"RFQ {rfq.side} {rfq.notional:g}m {rfq.pair} {rfq.tenor}", client)
    CR.put(f"client:{client}", {"last_request": {"pair": rfq.pair, "side": rfq.side, "notional": rfq.notional,
                                                 "tenor": rfq.tenor, "ideal": limits.target, "limit": limits.limit}},
           by=client)
    say(client, rfq.id, f"Request sent to the bank: {rfq.side} {rfq.notional:g}m {rfq.pair} {rfq.tenor}. "
        f"I'll negotiate for you and never go past {fmt(limits.limit, rfq.pair)}. Your limits stay private.",
        "client_agent")

    constraints = safe(lambda: get_constraints(rfq), None, "get_constraints", rfq.id, client)
    if constraints is None:
        msg = say(client, rfq.id, MSG_HOLD)
        return MessageOut(rfq_id=rfq.id, status="ERROR", client_message=msg)
    constraints = [*constraints, sales_constraint(client)]
    result = evaluate(rfq, constraints, S.clients.get(client), vol_regime=S.vol_regime)
    entry = Entry(rfq, constraints, result)
    entry.limits = limits
    S.negotiations[rfq.id] = entry
    S.active_rfq_by_client[client] = rfq.id
    return route(entry)


def route(entry: Entry) -> MessageOut:
    """After the arbiter (or a human decision): decline, wait for a human, or let the agents negotiate."""
    rfq, result, client = entry.rfq, entry.result, entry.rfq.client
    status = result.decision.status
    if result.conflict is not None:
        S.conflicts[result.conflict.id] = rfq.id
    if status == DecisionStatus.BLOCKED:
        entry.closed = True
        sent = say(client, rfq.id, MSG_DECLINE)
    elif status == DecisionStatus.SALES_DECIDES:
        S.open_conflicts[result.conflict.id] = rfq.id
        sent = say(client, rfq.id, "The desk is checking a detail on your request. I'll negotiate as soon as "
                   "they are ready.", "client_agent")
    elif status == DecisionStatus.TRADER_APPROVAL:
        sent = say(client, rfq.id, "This trade needs a trader's sign-off first. I'll negotiate right after.",
                   "client_agent")
    else:
        sent = launch_negotiation(entry)
    return MessageOut(rfq_id=rfq.id, status=entry.status, client_message=sent, waiting_for=waiting_for(entry))


def launch_negotiation(entry: Entry) -> str:
    rfq, res = entry.rfq, entry.result
    rules = CR.trader_rules()
    opening, floor = AN.bank_levels(rfq, res.floor, res.target, res.skew, res.vol_regime)
    outcome = AN.run(rfq, opening.final_price, floor.final_price, entry.limits.target, entry.limits.limit,
                     rules.get("concessions"))
    entry.agent = {"status": "NEGOTIATING", "rounds": [], "opening": opening, "floor": floor, "outcome": outcome,
                   "price": None, "trader_declined": False}
    steps: list[tuple] = []
    for r in outcome.rounds:
        steps.append(("bank_agent", r))
        crossed = (r.bank <= r.client) if rfq.side == "buy" else (r.bank >= r.client)
        if not crossed:
            steps.append(("client_agent", r))
    log("decision", rfq.id, "system", {"floor": res.floor, "target": res.target, "skew": res.skew,
        "opening": opening.final_price, "bank_floor_price": floor.final_price},
        f"Agents negotiate: bank opens {fmt(opening.final_price, rfq.pair)}, "
        f"floor {fmt(floor.final_price, rfq.pair)} ({res.floor:g}-{res.target:g} pips)", rfq.client)

    def play():
        for who, r in steps:
            if STEP_SECONDS:
                time.sleep(STEP_SECONDS)
            with S.lock:
                if S.negotiations.get(rfq.id) is not entry or entry.closed:
                    return
                if who == "bank_agent":
                    same = bool(entry.agent["rounds"]) and entry.agent["rounds"][-1]["bank"] == r.bank
                    entry.agent["rounds"].append({"n": r.n, "bank": r.bank, "client": None})
                    say(rfq.client, rfq.id, f"We stay at {fmt(r.bank, rfq.pair)}." if same else
                        f"We can offer {fmt(r.bank, rfq.pair)}." if r.n == 0 else
                        f"We can improve to {fmt(r.bank, rfq.pair)}.", "bank_agent")
                    log("offer", rfq.id, "bank_agent", {"round": r.n, "price": r.bank},
                        f"Bank agent offers {fmt(r.bank, rfq.pair)} (round {r.n})", rfq.client)
                else:
                    entry.agent["rounds"][-1]["client"] = r.client
                    say(rfq.client, rfq.id, f"I can do {fmt(r.client, rfq.pair)}.", "client_agent")
                    log("client_reply", rfq.id, "client_agent", {"round": r.n, "price": r.client},
                        f"Client agent bids {fmt(r.client, rfq.pair)} (round {r.n})", rfq.client)
        if STEP_SECONDS:
            time.sleep(STEP_SECONDS)
        with S.lock:
            if S.negotiations.get(rfq.id) is entry and not entry.closed:
                finish(entry)

    if STEP_SECONDS:
        threading.Thread(target=play, daemon=True).start()
        return f"Request sent to the bank: {rfq.side} {rfq.notional:g}m {rfq.pair} {rfq.tenor}."
    play()
    return S.outbox[rfq.client][-1]["text"]


def finish(entry: Entry) -> None:
    out: AN.Result = entry.agent["outcome"]
    if out.outcome == "deal":
        book_deal(entry, out.price, how="agents agreed")
        return
    rfq = entry.rfq
    entry.agent["status"] = "NO_AGREEMENT"
    word = "above your maximum" if rfq.side == "buy" else "below your minimum"
    say(rfq.client, rfq.id, f"No agreement within your limits: the bank's best is {fmt(out.bank_best, rfq.pair)}, "
        f"{word} {fmt(out.client_best, rfq.pair)}. Accept the bank's price, or give me a new limit.",
        "client_agent", action={"type": "decide", "bank_best": out.bank_best, "your_limit": out.client_best})
    log("decision", rfq.id, "system", {"bank_best": out.bank_best, "client_best": out.client_best,
        "gap_pips": out.gap_pips}, f"No zone of agreement ({out.gap_pips:g} pips apart): human decision needed",
        rfq.client)


def book_deal(entry: Entry, price: float, how: str, by: str | None = None) -> None:
    rfq, client = entry.rfq, entry.rfq.client
    margin = AN.margin_at(rfq, price, entry.agent["opening"])
    bd = build_price(rfq, max(margin, 0.0), skew_pips=entry.result.skew, vol_regime=entry.result.vol_regime)
    bd = bd.model_copy(update={"final_price": price, "margin": margin})   # may be below the floor if the trader said so
    entry.agent.update(status="WON", price=price, breakdown=bd, margin=margin)
    entry.closed = True
    prof = S.clients.get(client)
    if prof is not None:
        prof["credit_used"] = round(float(prof.get("credit_used", 0)) + credit_exposure(rfq), 4)
    view = client_view(bd)
    quote = {**view, "valid_until": view["valid_until"].isoformat()}
    verb = "buy" if rfq.side == "buy" else "sell"
    limit = f" (your limit {fmt(entry.limits.limit, rfq.pair)})" if entry.limits and how == "agents agreed" else ""
    say(client, rfq.id, f"Deal done: you {verb} {rfq.notional:g}m {rfq.pair} {rfq.tenor} at {fmt(price, rfq.pair)}"
        f"{limit}. Confirmation to follow.", None, quote=quote)
    rounds = len(entry.agent.get("rounds", []))
    log("outcome", rfq.id, by or "system", {"won": True, "price": price, "margin": margin, "how": how,
        "rounds": rounds}, f"WON at {fmt(price, rfq.pair)} ({margin:g} pip margin, {how})", client)
    safe(lambda: record_outcome(Outcome(rfq_id=rfq.id, won=True, final_margin=margin, rounds=rounds)), None,
         "record_outcome", rfq.id, client)
    CR.remember("trader", f"Deal with {client}: {verb} {rfq.notional:g}m {rfq.pair} {rfq.tenor} at {price} "
                f"({margin:g} pip margin, {how}).")


def close_lost(entry: Entry, reason: str) -> None:
    entry.agent["status"] = "LOST"
    entry.closed = True
    log("outcome", entry.rfq.id, "system", {"won": False, "reason": reason}, f"LOST: {reason}", entry.rfq.client)
    safe(lambda: record_outcome(Outcome(rfq_id=entry.rfq.id, won=False, rounds=len(entry.agent["rounds"]))),
         None, "record_outcome", entry.rfq.id, entry.rfq.client)


def continue_request(entry: Entry, text: str) -> MessageOut:
    """The client talks to its agent while a request is open."""
    rfq, client = entry.rfq, entry.rfq.client
    if entry.agent is None or entry.agent["status"] == "NEGOTIATING":
        msg = say(client, rfq.id, "I'm negotiating with the bank right now, I'll tell you as soon as it's done.",
                  "client_agent")
        return MessageOut(rfq_id=rfq.id, status=entry.status, client_message=msg)
    out: AN.Result = entry.agent["outcome"]          # NO_AGREEMENT: the client decides
    new_limit = CA.new_limit_from(text, rfq.side, market_mid(rfq))
    if new_limit is not None:
        entry.limits = CA.Limits(target=entry.limits.target, limit=new_limit)
        CR.put(f"client:{client}", {"last_request": {"limit": new_limit}}, by=client)
        say(client, rfq.id, f"New limit {fmt(new_limit, rfq.pair)}: back to the bank.", "client_agent")
        sent = launch_negotiation(entry)
        return MessageOut(rfq_id=rfq.id, status=entry.status, client_message=sent)
    if CA.is_accept(text):
        log("client_reply", rfq.id, "client", {"accepted": out.bank_best}, "Client accepted the bank's best price",
            client)
        book_deal(entry, out.bank_best, how="client accepted the bank's best price", by="client")
        return MessageOut(rfq_id=rfq.id, status=entry.status, client_message=S.outbox[client][-1]["text"])
    if CA.is_decline(text):
        close_lost(entry, "the client kept its limit")
        msg = say(client, rfq.id, "Understood, I cancelled the request. Your limit was kept.", "client_agent")
        return MessageOut(rfq_id=rfq.id, status=entry.status, client_message=msg)
    msg = say(client, rfq.id, f"The bank's best is {fmt(out.bank_best, rfq.pair)}. Say “accept”, give me a new "
              "limit, or say “cancel”.", "client_agent",
              action={"type": "decide", "bank_best": out.bank_best, "your_limit": out.client_best})
    return MessageOut(rfq_id=rfq.id, status=entry.status, client_message=msg)


@app.post("/messages", response_model=MessageOut, tags=["client"])
def post_message(msg: ClientMessage) -> MessageOut:
    with S.lock:
        return handle_client_message(msg.client, msg.text)


@app.get("/client/{client}/messages", response_model=list[ClientChatMessage], tags=["client"])
def client_messages(client: str) -> list[ClientChatMessage]:
    with S.lock:
        return [ClientChatMessage(**m) for m in S.outbox.get(client, [])]


# --- Internal: state ------------------------------------------------------------------

def check_timeouts() -> None:
    now = now_utc()
    for entry in S.negotiations.values():
        neg = entry.negotiation
        if neg is not None and neg.status == "OFFERED":
            N.check_timeout(neg, now)
            if neg.status == "LOST":
                deliver(entry.rfq.client, entry.rfq.id, neg.last_reply, entry)


def agent_view(entry: Entry) -> dict | None:
    """Bank-side view of the agents' negotiation: offers and bids only, never the client's limits
    (except its last bid, which it sent to the bank)."""
    a = entry.agent
    if a is None:
        return None
    out: AN.Result = a["outcome"]
    view = {"status": a["status"], "rounds": a["rounds"], "price": a["price"], "margin": a.get("margin"),
            "opening": a["opening"].final_price, "bank_floor_price": a["floor"].final_price,
            "trader_declined": a["trader_declined"]}
    if a["status"] in ("NO_AGREEMENT", "LOST") and out.outcome == "no_zone":
        view.update(client_best=out.client_best, bank_best=out.bank_best, gap_pips=out.gap_pips)
    return view


def summary_of(entry: Entry) -> dict:
    neg, res = entry.negotiation, entry.result
    latest = audit.get_events(rfq_id=entry.rfq.id, limit=1)
    if entry.agent is not None:
        a = entry.agent
        bd = a.get("breakdown") or a["opening"]
        last_bank = a["rounds"][-1]["bank"] if a["rounds"] else None
        return {
            "rfq_id": entry.rfq.id, "client": entry.rfq.client, "rfq": entry.rfq.model_dump(mode="json"),
            "status": entry.status, "closed": entry.closed, "waiting_for": waiting_for(entry),
            "round": len(a["rounds"]), "margin": a.get("margin"),
            "floor": res.floor, "target": res.target, "skew": res.skew,
            "client_price": a["price"] if a["price"] is not None else last_bank,
            "breakdown": bd.model_dump(mode="json"),
            "checks": [c.model_dump() for c in res.checks], "reasons": res.decision.reasons,
            "trader_summary": None, "conflict": res.conflict.model_dump(mode="json") if res.conflict else None,
            "latest": latest[0]["summary"] if latest else None, "agent": agent_view(entry),
        }
    return {
        "rfq_id": entry.rfq.id, "client": entry.rfq.client, "rfq": entry.rfq.model_dump(mode="json"),
        "status": entry.status, "closed": entry.closed, "waiting_for": waiting_for(entry),
        "round": neg.round if neg else 0,
        "margin": neg.current_margin if neg else res.target,
        "floor": neg.floor if neg else res.floor, "target": neg.target if neg else res.target,
        "skew": res.skew,
        "client_price": neg.breakdown.final_price if neg else (res.breakdown.final_price if res.breakdown else None),
        "breakdown": (neg.breakdown if neg else res.breakdown).model_dump(mode="json")
        if (neg or res.breakdown) else None,
        "checks": [c.model_dump() for c in res.checks],
        "reasons": res.decision.reasons,
        "trader_summary": neg.trader_summary if neg else None,
        "conflict": res.conflict.model_dump(mode="json") if res.conflict else None,
        "latest": latest[0]["summary"] if latest else None, "agent": None,
    }


def pending_trader() -> list[dict]:
    out = []
    for e in S.negotiations.values():
        if e.agent is not None and e.agent["status"] == "NO_AGREEMENT" and not e.agent["trader_declined"]:
            o: AN.Result = e.agent["outcome"]
            out.append({"rfq_id": e.rfq.id, "client": e.rfq.client, "kind": "no_zone", "client_best": o.client_best,
                        "bank_best": o.bank_best, "gap_pips": o.gap_pips,
                        "summary": f"Client's best bid {fmt(o.client_best, e.rfq.pair)} is {o.gap_pips:g} pips past "
                                   f"our floor {fmt(o.bank_best, e.rfq.pair)}. Trade at the client's price?"})
            continue
        if e.closed or e.status != "TRADER_APPROVAL":
            continue
        neg = e.negotiation
        out.append({"rfq_id": e.rfq.id, "client": e.rfq.client,
                    "kind": "below_floor" if neg else "four_eyes",
                    "summary": neg.trader_summary if neg else (e.result.decision.reasons or [""])[-1]})
    return out


@app.get("/state", tags=["internal"])
def get_state() -> dict:
    with S.lock:
        check_timeouts()
        return {
            "negotiations": [summary_of(e) for e in S.negotiations.values()],
            "pending_sales_approvals": list(S.pending_sales_approvals.values()),
            "pending_trader_approvals": pending_trader(),
            "open_conflicts": [S.negotiations[r].result.conflict.model_dump(mode="json")
                               for r in S.open_conflicts.values()],
            "vol_regime": S.vol_regime,
            "preferences": [p.model_dump(mode="json") for p in K.list_preferences()],
            "clients": S.clients,
        }


@app.get("/rfq/{rfq_id}", tags=["internal"])
def get_rfq(rfq_id: str) -> dict:
    with S.lock:
        entry = get_entry(rfq_id)
        return {**summary_of(entry),
                "constraints": [c.model_dump() for c in entry.constraints],
                "arbiter": entry.result.model_dump(mode="json"),
                "negotiation": entry.negotiation.model_dump(mode="json") if entry.negotiation else None,
                "pending_sales_approval": S.pending_sales_approvals.get(rfq_id),
                "timeline": audit.get_timeline(rfq_id)}


@app.get("/audit", tags=["internal"])
def get_audit(rfq_id: str | None = None, limit: int = 200) -> list[dict]:
    return audit.get_events(rfq_id=rfq_id, limit=limit)


# --- Sales ----------------------------------------------------------------------------

def pop_pending(rfq_id: str) -> dict:
    pending = S.pending_sales_approvals.pop(rfq_id, None)
    if pending is None:
        raise HTTPException(409, f"nothing pending for sales on {rfq_id}")
    return pending


def send_now(pending: dict, text: str | None = None) -> str:
    msg = {k: pending[k] for k in ("ts", "rfq_id", "text", "quote")}
    if text is not None:
        msg["text"] = text
    S.outbox.setdefault(pending["client"], []).append(msg)
    return msg["text"]


@app.post("/sales/approve", response_model=ActionOut, tags=["sales"])
def sales_approve(req: RfqRequest) -> ActionOut:
    with S.lock:
        entry = get_entry(req.rfq_id)
        pending = pop_pending(req.rfq_id)
        sent = send_now(pending)
        log("sales_action", req.rfq_id, f"sales:{req.by}", {"action": "approve", "text": sent},
            "Sales approved the reply", entry.rfq.client)
        return ActionOut(rfq_id=req.rfq_id, status=entry.status, sent=sent, waiting_for=waiting_for(entry))


@app.post("/sales/edit", response_model=ActionOut, tags=["sales"])
def sales_edit(req: EditRequest) -> ActionOut:
    with S.lock:
        entry = get_entry(req.rfq_id)
        pending = pop_pending(req.rfq_id)
        sent = send_now(pending, req.text)
        if entry.negotiation is not None:
            rerecord_override(entry.negotiation)
        log("sales_action", req.rfq_id, f"sales:{req.by}", {"action": "edit", "before": pending["text"], "after": sent},
            "Sales edited the reply", entry.rfq.client)
        return ActionOut(rfq_id=req.rfq_id, status=entry.status, sent=sent, waiting_for=waiting_for(entry))


@app.post("/sales/override", response_model=ActionOut, tags=["sales"])
def sales_override(req: OverrideRequest) -> ActionOut:
    with S.lock:
        entry = get_entry(req.rfq_id)
        neg = entry.negotiation
        if neg is None or neg.status != "OFFERED":
            raise HTTPException(409, "no open offer to re-price")
        try:
            reply = N.sales_reprice(neg, req.margin_pips, by=req.by)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        S.pending_sales_approvals.pop(req.rfq_id, None)
        msg = {"ts": now_utc().isoformat(), "rfq_id": req.rfq_id, "text": reply, "quote": quote_of(entry)}
        S.outbox.setdefault(entry.rfq.client, []).append(msg)      # the override is itself the approval
        return ActionOut(rfq_id=req.rfq_id, status=entry.status, sent=reply,
                         detail={"margin": neg.current_margin, "client_price": neg.breakdown.final_price,
                                 "warnings": neg.breakdown.warnings})


@app.post("/sales/decide-conflict", response_model=ActionOut, tags=["sales"])
def sales_decide_conflict(req: ConflictDecision) -> ActionOut:
    with S.lock:
        rfq_id = S.conflicts.get(req.conflict_id)
        if rfq_id is None:
            raise HTTPException(404, f"unknown conflict {req.conflict_id}")
        entry = S.negotiations[rfq_id]
        conflict = entry.result.conflict
        if conflict.kind == "risk":
            raise HTTPException(403, "Pending risk review: a risk conflict cannot be resolved by sales")
        if req.conflict_id not in S.open_conflicts:
            raise HTTPException(409, f"conflict {req.conflict_id} is not open (status {conflict.status})")
        try:
            floor, target = K.resolve(conflict, req.choice, req.decided_by, floor=req.floor, target=req.target)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        del S.open_conflicts[req.conflict_id]
        client = entry.rfq.client
        if entry.limits is not None:                          # agent flow: re-route with the decided range
            entry.result = continue_with_range(entry.rfq, entry.result, floor, target, S.clients[client])
            out = route(entry)
            return ActionOut(rfq_id=rfq_id, status=entry.status, sent=out.client_message,
                             waiting_for=waiting_for(entry), detail={"floor": floor, "target": target})
        result, neg = K.resume_after_decision(entry.rfq, entry.result, floor, target, S.clients[client])
        entry.result = result
        sent = None
        if neg is not None:
            entry.negotiation = neg
            sent = deliver(client, rfq_id, neg.last_reply, entry)
        elif result.decision.status == DecisionStatus.BLOCKED:
            entry.closed = True
            sent = deliver(client, rfq_id, MSG_DECLINE, entry)
        return ActionOut(rfq_id=rfq_id, status=entry.status, sent=sent, waiting_for=waiting_for(entry),
                         detail={"floor": floor, "target": target})


@app.get("/sales/preferences", tags=["sales"])
def sales_preferences() -> list[dict]:
    return [p.model_dump(mode="json") for p in K.list_preferences()]


@app.post("/sales/preferences/revoke", tags=["sales"])
def sales_revoke(req: RevokeRequest) -> dict:
    with S.lock:
        if not K.revoke_preference(req.client, req.conflict_type, by=req.by):
            raise HTTPException(404, f"no active preference for {req.client} / {req.conflict_type}")
        return {"revoked": True, "client": req.client, "conflict_type": req.conflict_type}


# --- Trader ---------------------------------------------------------------------------

@app.post("/trader/approve", response_model=ActionOut, tags=["trader"])
def trader_approve(req: TraderDecision) -> ActionOut:
    with S.lock:
        entry = get_entry(req.rfq_id)
        client = entry.rfq.client
        if entry.agent is not None:
            if entry.agent["status"] != "NO_AGREEMENT" or entry.agent["trader_declined"]:
                raise HTTPException(409, f"nothing pending for the trader on {req.rfq_id}")
            o: AN.Result = entry.agent["outcome"]
            log("trader_action", entry.rfq.id, f"trader:{req.trader}", {"approved": req.approved,
                "price": o.client_best, "gap_pips": o.gap_pips},
                f"Trader {'accepted' if req.approved else 'declined'} the client's price below the floor", client)
            if req.approved:
                book_deal(entry, o.client_best, how=f"trader {req.trader} accepted below the floor",
                          by=f"trader:{req.trader}")
            else:
                entry.agent["trader_declined"] = True
            return ActionOut(rfq_id=entry.rfq.id, status=entry.status, waiting_for=waiting_for(entry))
        if entry.closed or entry.status != "TRADER_APPROVAL":
            raise HTTPException(409, f"nothing pending for the trader on {req.rfq_id}")
        neg = entry.negotiation
        if neg is not None:                       # below-floor ask during a negotiation
            neg, reply = N.trader_decision(neg, req.approved, decided_by=req.trader)
            entry.negotiation = neg
            if neg.status == "WON":
                entry.closed = True
            sent = deliver(client, entry.rfq.id, reply, entry)
        else:                                     # four-eyes on the arbiter's proposal
            log("trader_action", entry.rfq.id, f"trader:{req.trader}", {"approved": req.approved,
                "proposal": entry.result.decision.reasons}, f"Trader {'approved' if req.approved else 'rejected'} "
                "the four-eyes proposal", client)
            if req.approved and entry.limits is not None:      # agents negotiate now
                entry.result = entry.result.model_copy(update={"decision": entry.result.decision.model_copy(
                    update={"status": DecisionStatus.NEGOTIATING})})
                sent = launch_negotiation(entry)
            elif req.approved:
                approved = entry.result.model_copy(update={"decision": entry.result.decision.model_copy(
                    update={"status": DecisionStatus.NEGOTIATING})})
                entry.negotiation = N.start(entry.rfq, approved, S.clients[client])
                sent = deliver(client, entry.rfq.id, entry.negotiation.last_reply, entry)
            else:
                entry.closed = True
                sent = deliver(client, entry.rfq.id, MSG_DECLINE, entry)
        return ActionOut(rfq_id=entry.rfq.id, status=entry.status, sent=sent, waiting_for=waiting_for(entry))


# --- Demo helpers ---------------------------------------------------------------------

def load_scenarios() -> dict:
    return json.loads((DATA_DIR / "scenarios.json").read_text())


PAIRS = ("EURUSD", "GBPUSD", "USDJPY")


def book_view() -> dict:
    book = P.get_positions()
    axes = {}
    for pair in PAIRS:
        wants, size = P.axe_for(pair, book)
        axes[pair] = {"net_millions": P.net_base_position(pair, book), "bank_wants_to": wants, "size": size}
    return {"positions": book, "axes": axes, "axe_min_millions": P.AXE_MIN_M}


@app.get("/trader/positions", tags=["trader"])
def trader_positions() -> dict:
    """INTERNAL: the bank's book and the resulting axes. Never shown to the client."""
    return book_view()


@app.post("/trader/positions", tags=["trader"])
def trader_set_position(req: PositionUpdate) -> dict:
    with S.lock:
        P.set_position(req.ccy, req.millions, by=req.by)
        return book_view()


@app.get("/criteria", tags=["internal"])
def get_criteria() -> dict:
    """Sales margins and trader rules (MongoDB copy; mirrored to Cognee Cloud when configured)."""
    from agents import store
    return {"sales": CR.get("sales"), "trader": CR.get("trader"), "cognee": store._cognee_enabled()}


@app.post("/criteria/sales", tags=["sales"])
def set_sales_criteria(req: SalesCriteria) -> dict:
    if req.min_margin > req.target_margin:
        raise HTTPException(400, "min margin must not exceed target margin")
    with S.lock:
        CR.put("sales", {f"tier_{req.tier}": {"min_margin": req.min_margin, "target_margin": req.target_margin}},
               by=req.by)
        return get_criteria()


@app.post("/criteria/trader", tags=["trader"])
def set_trader_criteria(req: TraderCriteria) -> dict:
    with S.lock:
        CR.put("trader", {"floor_margin": req.floor_margin, "axe_improve": req.axe_improve}, by=req.by)
        return get_criteria()


@app.get("/market/{pair}/{tenor}", tags=["client"])
def market(pair: str, tenor: str) -> dict:
    """Public indicative mid, so the client can set a sensible price range."""
    try:
        rfq = RFQ(id="mkt", client="public", pair=pair.upper(), side="buy", notional=1, tenor=tenor.upper(),
                  raw_text="")
        return {"pair": rfq.pair, "tenor": rfq.tenor, "mid": market_mid(rfq)}
    except Exception as exc:
        raise HTTPException(404, f"no market for {pair} {tenor}: {exc}")


@app.post("/market/regime", tags=["demo"])
def market_regime(req: RegimeRequest) -> dict:
    with S.lock:
        old, S.vol_regime = S.vol_regime, req.regime
        log("market", None, "system", {"from": old, "to": req.regime}, f"Market volatility regime: {req.regime}")
        return {"vol_regime": S.vol_regime}


@app.get("/demo/scenarios", tags=["demo"])
def demo_scenarios() -> dict:
    return load_scenarios()


@app.post("/demo/scenarios/{n}/next", tags=["demo"])
def demo_next(n: int) -> dict:
    with S.lock:
        scenarios = load_scenarios()
        key = next((k for k in scenarios if k.split("_")[0] == str(n)), None)
        if key is None:
            raise HTTPException(404, f"no scenario {n}")
        sc = scenarios[key]
        pos = S.scenario_pos.get(key, 0)
        if pos >= len(sc["messages"]):
            raise HTTPException(409, f"scenario {n} is finished (POST /reset to replay)")
        S.scenario_pos[key] = pos + 1
        text = sc["messages"][pos]
        out = handle_client_message(sc["client"], text)
        return {"scenario": key, "step": pos + 1, "of": len(sc["messages"]), "client": sc["client"],
                "client_text": text, **out.model_dump()}


@app.post("/reset", tags=["demo"])
def reset(full: bool = False) -> dict:
    with S.lock:
        S.reset()
        N.reset_memory()
        removed = 0
        if full:
            removed = len(K.list_preferences())
            K.PREFERENCES_PATH.unlink(missing_ok=True)
            archived = audit.archive_trail()
            P.reset_positions()
            CR.reset()
        log("market", None, "system", {"full": full}, f"Demo reset ({'full' if full else 'keeps preferences and audit'})")
        return {"reset": True, "full": full, "preferences_removed": removed,
                "audit": f"archived ({archived})" if full else "kept"}


@app.get("/health", tags=["demo"])
def health() -> dict:
    return {"ok": True, "agents": "fake" if settings.use_fake_agents else "real", "mongodb": audit.mongo_status()}


@app.exception_handler(Exception)
async def no_500(request: Request, exc: Exception) -> JSONResponse:
    """Demo safety net: log the error and answer 503 instead of a raw 500."""
    log("error", None, "system", {"path": request.url.path, "error": repr(exc)}, f"Unexpected error on {request.url.path}")
    return JSONResponse(status_code=503, content={"detail": f"temporary problem: {exc}"})
