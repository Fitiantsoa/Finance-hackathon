"""FastAPI backend. All endpoints are stubs. Owner: Person B.
Run from desk/:  uvicorn api.main:app --reload"""
from __future__ import annotations

from typing import Any

from fastapi import FastAPI
from pydantic import BaseModel

app = FastAPI(title="Agentic Sales-Trader Desk")


class ClientMessage(BaseModel):
    client: str
    text: str


class ApproveRequest(BaseModel):
    rfq_id: str


class OverrideRequest(BaseModel):
    rfq_id: str
    price: float
    reason: str = ""


class ConflictChoice(BaseModel):
    client: str
    conflict: str
    choice: str


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/messages")
def post_message(msg: ClientMessage) -> dict[str, Any]:
    # TODO(Person B): engine.negotiation.handle_message(msg.text, msg.client)
    return {"status": "stub", "reply": f"[stub] received from {msg.client}: {msg.text}"}


@app.get("/state")
def get_state() -> dict[str, Any]:
    # TODO(Person B): return open RFQs, current decisions, queues, published constraints.
    return {"status": "stub", "chat": [], "sales_queue": [], "trader_queue": [], "deal_room": []}


@app.post("/sales/approve")
def sales_approve(req: ApproveRequest) -> dict[str, Any]:
    # TODO(Person B): sales approves the proposed quote.
    return {"status": "stub", "rfq_id": req.rfq_id, "approved": True}


@app.post("/sales/override")
def sales_override(req: OverrideRequest) -> dict[str, Any]:
    # TODO(Person B): sales takes over with a manual price (Outcome.sales_override=True).
    return {"status": "stub", "rfq_id": req.rfq_id, "price": req.price}


@app.post("/sales/decide-conflict")
def sales_decide_conflict(req: ConflictChoice) -> dict[str, Any]:
    # TODO(Person B): call agents.record_sales_decision(req.client, req.conflict, req.choice).
    return {"status": "stub", "client": req.client, "choice": req.choice}


@app.post("/trader/approve")
def trader_approve(req: ApproveRequest) -> dict[str, Any]:
    # TODO(Person B): trader approves a quote above the auto-quote limit.
    return {"status": "stub", "rfq_id": req.rfq_id, "approved": True}


@app.get("/audit")
def get_audit() -> dict[str, Any]:
    # TODO(Person B): return engine.audit.recent_events().
    return {"status": "stub", "events": []}
