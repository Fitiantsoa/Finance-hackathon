"""FastAPI backend: the client, the salesperson and the trader around the desk. Owner: Person B.

Run from desk/:  uvicorn api.main:app --reload      (docs: http://localhost:8000/docs)

Client endpoints only ever return prices and reply text (pricing.client_view). Internal endpoints
(sales, trader) show everything. State is in memory, one process, guarded by a lock.
"""
from __future__ import annotations

import copy
import json
import threading
import uuid
from datetime import datetime, timezone
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from agents import get_constraints, parse_rfq, record_outcome
from engine import audit
from engine import conflicts as K
from engine import negotiation as N
from engine.arbiter import ArbiterResult, evaluate
from engine.pricing import client_view
from shared.config import DATA_DIR, settings
from shared.contracts import RFQ, Constraint, DecisionStatus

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

    @property
    def status(self) -> str:
        if self.negotiation is not None:
            return self.negotiation.status
        return self.result.decision.status.value

    def active(self) -> bool:
        """Does the client's next message continue this RFQ?"""
        if self.closed:
            return False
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
    waiting_for: Literal["sales", "trader"] | None = None


class ClientChatMessage(BaseModel):
    ts: str
    rfq_id: str | None
    text: str
    quote: dict | None = None   # pair, tenor, side, notional, final_price, valid_until only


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


class RegimeRequest(BaseModel):
    regime: Literal["normal", "high"]


class ActionOut(BaseModel):
    rfq_id: str | None = None
    status: str
    sent: str | None = None
    waiting_for: Literal["sales", "trader"] | None = None
    detail: dict = Field(default_factory=dict)


# --- Client ---------------------------------------------------------------------------

def handle_client_message(client: str, text: str) -> MessageOut:
    now = now_utc()
    log("message_received", S.active_rfq_by_client.get(client), "client", {"text": text}, f"{client}: {text}", client)

    # Existing RFQ
    rfq_id = S.active_rfq_by_client.get(client)
    entry = S.negotiations.get(rfq_id) if rfq_id else None
    if entry is not None and entry.active():
        if entry.negotiation is None:     # waiting for sales or the trader
            return MessageOut(rfq_id=entry.rfq.id, status=entry.status,
                              client_message=deliver(client, entry.rfq.id, MSG_HOLD, entry),
                              waiting_for=waiting_for(entry))
        neg, reply = safe(lambda: N.on_client_message(entry.negotiation, text, now=now),
                          (entry.negotiation, MSG_HOLD), "on_client_message", entry.rfq.id, client)
        entry.negotiation = neg
        if neg.status == "WON":
            entry.closed = True       # LOST stays active only while we wait for the client's feedback
        return MessageOut(rfq_id=entry.rfq.id, status=entry.status,
                          client_message=deliver(client, entry.rfq.id, reply, entry), waiting_for=waiting_for(entry))

    # New message without an RFQ: screen it first (no price is ever given to these)
    if N.detect_intent(text).intent == "SUSPICIOUS":
        log("guardrail", None, "system", {"text": text}, "Suspicious message before any RFQ", client)
        S.outbox.setdefault(client, []).append({"ts": now_utc().isoformat(), "rfq_id": None, "text": MSG_GUARDRAIL,
                                                "quote": None})
        return MessageOut(rfq_id=None, status="GUARDRAIL", client_message=MSG_GUARDRAIL)

    parsed = safe(lambda: parse_rfq(text), None, "parse_rfq", None, client)
    if parsed is None:
        S.outbox.setdefault(client, []).append({"ts": now_utc().isoformat(), "rfq_id": None, "text": MSG_NEED_DETAILS,
                                                "quote": None})
        return MessageOut(rfq_id=None, status="NEED_DETAILS", client_message=MSG_NEED_DETAILS)
    rfq = parsed.model_copy(update={"id": f"rfq-{uuid.uuid4().hex[:8]}", "client": client, "raw_text": text})
    log("rfq_parsed", rfq.id, "system", rfq, f"RFQ {rfq.side} {rfq.notional:g}m {rfq.pair} {rfq.tenor}", client)

    constraints = safe(lambda: get_constraints(rfq), None, "get_constraints", rfq.id, client)
    if constraints is None:
        S.outbox.setdefault(client, []).append({"ts": now_utc().isoformat(), "rfq_id": rfq.id, "text": MSG_HOLD,
                                                "quote": None})
        return MessageOut(rfq_id=rfq.id, status="ERROR", client_message=MSG_HOLD)

    result = evaluate(rfq, constraints, S.clients.get(client), vol_regime=S.vol_regime)
    entry = Entry(rfq, constraints, result)
    S.negotiations[rfq.id] = entry
    S.active_rfq_by_client[client] = rfq.id
    status = result.decision.status

    if result.conflict is not None:
        S.conflicts[result.conflict.id] = rfq.id
    if status == DecisionStatus.BLOCKED:
        entry.closed = True
        sent = deliver(client, rfq.id, MSG_DECLINE, entry)
    elif status == DecisionStatus.SALES_DECIDES:
        S.open_conflicts[result.conflict.id] = rfq.id
        sent = deliver(client, rfq.id, MSG_HOLD, entry)
    elif status == DecisionStatus.TRADER_APPROVAL:
        sent = deliver(client, rfq.id, MSG_HOLD, entry)
    else:
        neg = safe(lambda: N.start(rfq, result, S.clients[client], now=now), None, "start", rfq.id, client)
        if neg is None:
            entry.closed = True
            sent = deliver(client, rfq.id, MSG_HOLD, entry)
        else:
            entry.negotiation = neg
            sent = deliver(client, rfq.id, neg.last_reply, entry)
    return MessageOut(rfq_id=rfq.id, status=entry.status, client_message=sent, waiting_for=waiting_for(entry))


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


def summary_of(entry: Entry) -> dict:
    neg, res = entry.negotiation, entry.result
    latest = audit.get_events(rfq_id=entry.rfq.id, limit=1)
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
        "latest": latest[0]["summary"] if latest else None,
    }


def pending_trader() -> list[dict]:
    out = []
    for e in S.negotiations.values():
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
        if entry.closed or entry.status != "TRADER_APPROVAL":
            raise HTTPException(409, f"nothing pending for the trader on {req.rfq_id}")
        client = entry.rfq.client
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
            if req.approved:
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
