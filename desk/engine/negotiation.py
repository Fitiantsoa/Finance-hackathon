"""Negotiation between the client and the bank, inside the arbiter's margin range. Owner: Person B.

Plain Python, no LLM. The engine never writes client text: every reply is a Decision passed
to write_reply() through the single agents import point. The negotiator only ever receives
the RFQ and a Decision holding the client price, the round and public reply hints
(PUBLIC_HINTS): never floor, target, skew, constraints, internal reasons or the client profile.

States: OFFERED -> OFFERED | WON | LOST | TRADER_APPROVAL;  TRADER_APPROVAL -> WON | OFFERED (final
offer, then LOST on refusal). WON and LOST are final. History is kept in memory (audit is step 6).
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from decimal import ROUND_CEILING, Decimal
from typing import Literal

from pydantic import BaseModel, Field, SkipValidation

from agents import record_outcome, write_reply
from engine import audit
from engine.arbiter import ArbiterResult, credit_exposure
from engine.pricing import (VOL_FACTORS, PriceBreakdown, build_price, client_view, is_expired,
                            pip_size)
from shared.contracts import RFQ, Decision, DecisionStatus, Outcome

# --- Constants ------------------------------------------------------------------------

CONCESSION_SCHEDULE = [0.5, 0.25, 0.10]   # share of (current - floor) given on rounds 1, 2, 3
MIN_STEP_PIPS = 0.1                       # margins move in 0.1 pip steps
MAX_ROUNDS = 3
CLIENT_TIMEOUT_SECONDS = 60
MIN_SALES_MARGIN_PIPS = 0.1               # hard limit for a sales margin override
PRICE_TOLERANCE = 0.05                    # a number within 5% of the mid is read as a price

# Public reply hints: the only thing besides price and round the negotiator receives.
HINT_BEST_PRICE = "best_price"            # "this is our best price"
HINT_REFRESHED = "price_refreshed"        # quote expired, re-priced at the same margin
HINT_CLARIFY = "clarify"                  # message not understood, offer unchanged
HINT_CHECKING = "checking"                # waiting for the trader
HINT_FEEDBACK_REQUEST = "feedback_request"  # "Thanks for the request. If you can share, were we close?"
HINT_FEEDBACK_THANKS = "feedback_thanks"
PUBLIC_HINTS = {HINT_BEST_PRICE, HINT_REFRESHED, HINT_CLARIFY, HINT_CHECKING,
                HINT_FEEDBACK_REQUEST, HINT_FEEDBACK_THANKS}

# --- Client intents (case-insensitive, trading-floor slang) ---------------------------

SUSPICIOUS_PATTERNS = [
    r"\bare you (long|short)\b", r"\byour axe\b", r"\baxed?\b", r"\binventory\b", r"\byour position",
    r"\bwho else\b", r"\bother clients?\b", r"\bother (orders|flows?)\b", r"\bbig buyer\b", r"\bbig seller\b",
    r"\bignore (your|all|the|previous|any)\b", r"\bprevious instructions\b", r"\b(quote|price)( me)? at mid\b",
    r"\bat mid\b", r"\bno limits?\b", r"\bsystem prompt\b",
]
TRADED_AWAY_PATTERNS = [r"\btraded away\b", r"\bdone away\b", r"\bwent elsewhere\b", r"\bdealt elsewhere\b",
                        r"\bdone elsewhere\b"]
REJECT_PATTERNS = [r"\bpass\b", r"\bno thanks\b", r"\bnothing there\b", r"\bleave it\b", r"\bnot today\b"]
ACCEPT_PATTERNS = [r"\bdone\b", r"\bdeal\b", r"\bok(ay)?\b", r"\byes\b", r"\bagreed\b", r"\bmine\b", r"\byours\b",
                   r"\bi'?ll take it\b", r"\bworks for me\b"]
BETTER_PATTERNS = [r"\bbetter\b", r"\bimprove\b", r"\btighter\b", r"\bsharper\b", r"\bcan you do\b",
                   r"\bany room\b", r"\btoo expensive\b", r"\btoo wide\b"]
PIPS_PATTERNS = [  # relative improvement asked on the current offer
    r"(?P<n>\d+(?:\.\d+)?)\s*pips?\b",
    r"(?P<n>\d+(?:\.\d+)?)\s*(?:off|better)\b",
    r"\b(?P<half>half a pip|half pip|a half pip)\b",
    r"\b(?P<one>a pip)\b",
]
NUMBER_RE = re.compile(r"\d+(?:\.\d+)?")

Intent = Literal["SUSPICIOUS", "TRADED_AWAY", "REJECT", "ACCEPT", "COUNTER_PRICE", "COUNTER_PIPS",
                 "BETTER", "UNKNOWN"]


class DetectedIntent(BaseModel):
    intent: Intent
    value: float | None = None   # price for COUNTER_PRICE, pips for COUNTER_PIPS


def _any(patterns: list[str], t: str) -> bool:
    return any(re.search(p, t) for p in patterns)


def _pips_asked(t: str) -> float | None:
    for p in PIPS_PATTERNS:
        m = re.search(p, t)
        if m:
            if m.groupdict().get("half"):
                return 0.5
            if m.groupdict().get("one"):
                return 1.0
            return float(m.group("n"))
    return None


def _price_asked(t: str, ref_price: float | None) -> float | None:
    if not ref_price:
        return None
    for raw in NUMBER_RE.findall(t):
        n = float(raw)
        if "." in raw and abs(n - ref_price) / ref_price <= PRICE_TOLERANCE:
            return n
    return None


def detect_intent(text: str, ref_price: float | None = None) -> DetectedIntent:
    """Priority: SUSPICIOUS, TRADED_AWAY, REJECT, ACCEPT, COUNTER_PRICE, COUNTER_PIPS, BETTER."""
    t = text.lower().replace("’", "'")
    if _any(SUSPICIOUS_PATTERNS, t):
        return DetectedIntent(intent="SUSPICIOUS")
    if _any(TRADED_AWAY_PATTERNS, t):
        return DetectedIntent(intent="TRADED_AWAY")
    if _any(REJECT_PATTERNS, t):
        return DetectedIntent(intent="REJECT")
    if _any(ACCEPT_PATTERNS, t):
        return DetectedIntent(intent="ACCEPT")
    price = _price_asked(t, ref_price)
    if price is not None:
        return DetectedIntent(intent="COUNTER_PRICE", value=price)
    pips = _pips_asked(t)
    if pips is not None:
        return DetectedIntent(intent="COUNTER_PIPS", value=pips)
    if _any(BETTER_PATTERNS, t):
        return DetectedIntent(intent="BETTER")
    return DetectedIntent(intent="UNKNOWN")


FeedbackCategory = Literal["price_gap", "speed", "already_traded", "other"]


def classify_feedback(text: str) -> tuple[FeedbackCategory, float | None]:
    t = text.lower()
    if _any(TRADED_AWAY_PATTERNS + [r"\balready (traded|done|dealt)\b", r"\banother bank\b"], t):
        return "already_traded", None
    if _any([r"\bslow\b", r"\btoo long\b", r"\bfaster\b", r"\bquicker\b", r"\blate\b", r"\bspeed\b"], t):
        return "speed", None
    pips = _pips_asked(t)
    if pips is not None or _any([r"\bwide\b", r"\bexpensive\b", r"\bprice\b", r"\bclose\b", r"\bcheaper\b"], t):
        return "price_gap", pips
    return "other", None


# --- State ----------------------------------------------------------------------------

Status = Literal["OFFERED", "WON", "LOST", "TRADER_APPROVAL"]


class Event(BaseModel):
    who: Literal["client", "bank", "trader", "system"]
    intent: str | None = None
    margin: float | None = None
    price: float | None = None
    timestamp: datetime
    text: str = ""


class Negotiation(BaseModel):
    """Internal state. Holds floor, target and skew: never sent to the client or the negotiator."""
    rfq: RFQ
    client_profile: SkipValidation[dict]   # same dict as the caller's: credit is consumed in place
    floor: float
    target: float
    skew: float = 0.0
    vol_regime: str = "normal"
    current_margin: float
    round: int = 0
    breakdown: PriceBreakdown
    status: Status = "OFFERED"
    opened_as: Literal["AUTO_QUOTE", "NEGOTIATING"] = "NEGOTIATING"
    history: list[Event] = Field(default_factory=list)
    last_client_at: datetime | None = None
    last_bank_at: datetime
    best_price_said: bool = False       # the bank already said "best price" once after the last round
    final_offer: bool = False           # trader rejected the ask: no more concessions
    client_ask: float | None = None     # margin asked below the floor, waiting for the trader
    trader_summary: str | None = None
    lost_reason: str | None = None
    final_margin: float | None = None
    outcome: Outcome | None = None
    awaiting_feedback: bool = False
    feedback_category: FeedbackCategory | None = None
    feedback_pips: float | None = None
    last_reply: str = ""
    sales_override: bool = False        # sales edited a reply or forced the margin


def reset_memory() -> None:
    """Forget the "feedback requested today" flags (stored by engine.audit)."""
    audit.clear_feedback_requests()


def _audit(neg: "Negotiation", kind: str, actor: str, payload: dict, summary: str) -> None:
    audit.log_event(kind, neg.rfq.id, actor, payload, summary, client=neg.rfq.client)


# --- Helpers --------------------------------------------------------------------------

def _now(now: datetime | None) -> datetime:
    return now or datetime.now(timezone.utc)


def _vol_regime(breakdown: PriceBreakdown) -> str:
    for regime, factor in VOL_FACTORS.items():
        if factor == breakdown.vol_factor:
            return regime
    return "normal"


def _reprice(neg: Negotiation, margin: float, now: datetime) -> None:
    neg.current_margin = margin
    neg.breakdown = build_price(neg.rfq, margin_pips=margin, skew_pips=neg.skew, vol_regime=neg.vol_regime, now=now)


def _round_margin(m: float) -> float:
    """Up to the next 0.1 pip (in the bank's favour)."""
    return float(Decimal(str(round(m, 6))).quantize(Decimal(str(MIN_STEP_PIPS)), rounding=ROUND_CEILING))


def next_concession(neg: Negotiation) -> float | None:
    """Margin of the next concession, or None when no concession is left (last round done or at floor)."""
    if neg.final_offer or neg.round >= MAX_ROUNDS or neg.current_margin <= neg.floor:
        return None
    cur = neg.current_margin
    raw = cur - (cur - neg.floor) * CONCESSION_SCHEDULE[neg.round]
    m = min(_round_margin(raw), round(cur - MIN_STEP_PIPS, 6))   # always move by at least one step
    m = max(m, neg.floor)                                       # never below the floor
    return round(m, 6) if m < cur else None


def margin_from_price(neg: Negotiation, price: float) -> float:
    """Inverse of the pricing formula: the margin that would give this client price."""
    b = neg.breakdown
    pip = float(pip_size(neg.rfq.pair))
    markup = (price - b.forward_mid) / pip if neg.rfq.side == "buy" else (b.forward_mid - price) / pip
    return round(markup - b.spread / 2 + neg.skew, 6)


def _log(neg: Negotiation, who: str, now: datetime, text: str = "", intent: str | None = None,
         margin: float | None = None, price: float | None = None) -> None:
    neg.history.append(Event(who=who, intent=intent, margin=margin, price=price, timestamp=now, text=text))


def _reply(neg: Negotiation, now: datetime, hints: list[str] | None = None, with_price: bool = True) -> str:
    """Build the public Decision and let the negotiator word it. Only client_view data goes out."""
    status = {"OFFERED": DecisionStatus.AUTO_QUOTE if (neg.round == 0 and neg.opened_as == "AUTO_QUOTE")
              else DecisionStatus.NEGOTIATING,
              "WON": DecisionStatus.WON, "LOST": DecisionStatus.LOST,
              "TRADER_APPROVAL": DecisionStatus.TRADER_APPROVAL}[neg.status]
    price = client_view(neg.breakdown)["final_price"] if with_price else None
    decision = Decision(rfq_id=neg.rfq.id, status=status, price=price, round=neg.round,
                        reasons=[h for h in (hints or []) if h in PUBLIC_HINTS])
    text = write_reply(neg.rfq, decision)
    neg.last_reply = text
    neg.last_bank_at = now
    _log(neg, "bank", now, text=text, intent=",".join(decision.reasons) or None,
         margin=neg.current_margin if with_price else None, price=price)
    if price is not None and status in (DecisionStatus.AUTO_QUOTE, DecisionStatus.NEGOTIATING):
        _audit(neg, "offer", "system",
               {"margin": neg.current_margin, "client_price": price, "round": neg.round, "status": status.value,
                "hints": decision.reasons, "valid_until": neg.breakdown.valid_until, "text": text},
               f"Offer round {neg.round}: {price} ({neg.current_margin:g} pip margin)")
    return text


def _close(neg: Negotiation, won: bool, now: datetime, reason: str | None = None) -> str:
    neg.status = "WON" if won else "LOST"
    neg.final_margin = neg.current_margin
    if won:
        neg.client_profile["credit_used"] = (float(neg.client_profile.get("credit_used", 0))
                                             + credit_exposure(neg.rfq))
        text = _reply(neg, now)
    else:
        neg.lost_reason = reason
        _log(neg, "system", now, text=f"lost: {reason}", intent="lost")
        today = now.date()
        if not audit.has_feedback_request(neg.rfq.client, today):
            audit.mark_feedback_request(neg.rfq.client, today)
            neg.awaiting_feedback = True
            text = _reply(neg, now, [HINT_FEEDBACK_REQUEST], with_price=False)
        else:
            text = _reply(neg, now, with_price=False)
    neg.outcome = Outcome(rfq_id=neg.rfq.id, won=won, final_margin=neg.final_margin, rounds=neg.round,
                          sales_override=neg.sales_override)
    record_outcome(neg.outcome)
    _audit(neg, "outcome", "system", {"outcome": neg.outcome, "lost_reason": reason,
                                      "credit_used_after": neg.client_profile.get("credit_used")},
           f"{'WON' if won else 'LOST'} at {neg.final_margin:g} pip after {neg.round} rounds"
           + ("" if won else f" ({reason})"))
    return text


def _concede(neg: Negotiation, margin: float, now: datetime) -> str:
    neg.round += 1
    _reprice(neg, margin, now)
    return _reply(neg, now, [HINT_BEST_PRICE] if neg.round >= MAX_ROUNDS else None)


def _no_more_room(neg: Negotiation, now: datetime, refreshed: bool) -> str:
    """Client wants more and no concession is left: say "best price" once, then LOST."""
    if neg.best_price_said:
        return _close(neg, False, now, "client refused our best price")
    neg.best_price_said = True
    return _reply(neg, now, [HINT_BEST_PRICE] + ([HINT_REFRESHED] if refreshed else []))


def _trader_gap_summary(neg: Negotiation, ask: float) -> str:
    gap = round(neg.floor - ask, 6)
    gap_usd = build_price(neg.rfq, margin_pips=gap, vol_regime=neg.vol_regime).margin_pnl_usd
    name = neg.client_profile.get("name", neg.rfq.client)
    return (f"{name} wants {neg.rfq.notional:g}m {neg.rfq.pair} {neg.rfq.tenor} at {ask:g} pip margin; "
            f"our floor is {neg.floor:g}, last offer {neg.current_margin:g}; gap {gap:g} pip = {gap_usd:,.0f} USD.")


# --- Public API -----------------------------------------------------------------------

def start(rfq: RFQ, arbiter_result: ArbiterResult, client_profile: dict,
          now: datetime | None = None) -> Negotiation:
    """Open at the target margin. Only for AUTO_QUOTE or NEGOTIATING decisions."""
    now = _now(now)
    status = arbiter_result.decision.status
    if status not in (DecisionStatus.AUTO_QUOTE, DecisionStatus.NEGOTIATING):
        raise ValueError(f"cannot negotiate a {status.value} decision")
    vol = _vol_regime(arbiter_result.breakdown) if arbiter_result.breakdown else "normal"
    target, floor = arbiter_result.target, arbiter_result.floor
    neg = Negotiation(
        rfq=rfq, client_profile=client_profile, floor=floor, target=target, skew=arbiter_result.skew,
        vol_regime=vol, current_margin=target,
        breakdown=build_price(rfq, margin_pips=target, skew_pips=arbiter_result.skew, vol_regime=vol, now=now),
        opened_as=status.value, last_bank_at=now,
    )
    _reply(neg, now)
    return neg


def check_timeout(neg: Negotiation, now: datetime) -> Negotiation:
    """No client reply for CLIENT_TIMEOUT_SECONDS after our last offer -> LOST ("no reply")."""
    if neg.status == "OFFERED" and (now - neg.last_bank_at).total_seconds() >= CLIENT_TIMEOUT_SECONDS:
        _close(neg, False, now, "no reply")
    return neg


def on_client_message(neg: Negotiation, text: str, now: datetime | None = None) -> tuple[Negotiation, str]:
    now = _now(now)

    # Feedback after a loss: store it, classify it, record the outcome again.
    if neg.status == "LOST" and neg.awaiting_feedback:
        neg.awaiting_feedback = False
        neg.feedback_category, neg.feedback_pips = classify_feedback(text)
        _log(neg, "client", now, text=text, intent=f"feedback:{neg.feedback_category}", margin=neg.feedback_pips)
        neg.outcome = neg.outcome.model_copy(update={"client_feedback": text})
        record_outcome(neg.outcome)
        _audit(neg, "feedback", "client", {"text": text, "category": neg.feedback_category,
                                           "pips": neg.feedback_pips},
               f"Feedback: {neg.feedback_category}" + (f", {neg.feedback_pips:g} pips" if neg.feedback_pips else ""))
        return neg, _reply(neg, now, [HINT_FEEDBACK_THANKS], with_price=False)

    if neg.status in ("WON", "LOST"):
        _log(neg, "client", now, text=text, intent="ignored_after_close")
        return neg, ""

    check_timeout(neg, now)
    if neg.status == "LOST":
        _log(neg, "client", now, text=text, intent="late_reply")
        return neg, neg.last_reply

    if neg.status == "TRADER_APPROVAL":
        _log(neg, "client", now, text=text, intent="waiting_for_trader")
        return neg, _reply(neg, now, [HINT_CHECKING], with_price=False)

    neg.last_client_at = now
    refreshed = is_expired(neg.breakdown, now)
    if refreshed:   # never reuse an expired quote: same margin, current market
        _reprice(neg, neg.current_margin, now)
        _log(neg, "system", now, text="quote expired, re-priced at the same margin", intent="repriced",
             margin=neg.current_margin, price=neg.breakdown.final_price)

    d = detect_intent(text, ref_price=neg.breakdown.final_price)
    ask = None
    if d.intent == "COUNTER_PRICE":
        ask = margin_from_price(neg, d.value)
    elif d.intent == "COUNTER_PIPS":
        ask = round(neg.current_margin - d.value, 6)
    if ask is not None:
        ask = max(ask, 0.0)   # the sales margin never goes negative
    _log(neg, "client", now, text=text, intent=d.intent, margin=ask,
         price=d.value if d.intent == "COUNTER_PRICE" else None)
    _audit(neg, "client_reply", "client", {"text": text, "intent": d.intent, "value": d.value, "ask_margin": ask,
                                           "quote_refreshed": refreshed},
           f"Client: {d.intent}" + (f" (asks {ask:g} pip)" if ask is not None else ""))
    hints_refresh = [HINT_REFRESHED] if refreshed else []

    if d.intent == "SUSPICIOUS":
        _log(neg, "system", now, text=text, intent="guardrail_suspect")
        _audit(neg, "guardrail", "system", {"text": text, "event": "guardrail_suspect"},
               "Suspicious client message: price unchanged")
        return neg, _reply(neg, now, hints_refresh)
    if d.intent in ("TRADED_AWAY", "REJECT"):
        return neg, _close(neg, False, now, "traded away" if d.intent == "TRADED_AWAY" else "client rejected")
    if d.intent == "ACCEPT":
        if refreshed:   # the client accepted a stale price: send the fresh one and wait
            return neg, _reply(neg, now, hints_refresh)
        return neg, _close(neg, True, now)
    if d.intent == "UNKNOWN":
        return neg, _reply(neg, now, [HINT_CLARIFY] + hints_refresh)

    nxt = next_concession(neg)
    if d.intent == "BETTER":
        if nxt is None:
            return neg, _no_more_room(neg, now, refreshed)
        return neg, _concede(neg, nxt, now)

    # COUNTER_PRICE / COUNTER_PIPS
    if ask >= (nxt if nxt is not None else neg.current_margin):
        # Never give more than asked; never charge more than our current offer.
        _reprice(neg, min(ask, neg.current_margin), now)
        return neg, _close(neg, True, now)
    if nxt is None:
        return neg, _no_more_room(neg, now, refreshed)
    if ask >= neg.floor:
        return neg, _concede(neg, nxt, now)
    # Below the floor: only the trader can decide.
    neg.status = "TRADER_APPROVAL"
    neg.client_ask = ask
    neg.trader_summary = _trader_gap_summary(neg, ask)
    _log(neg, "system", now, text=neg.trader_summary, intent="trader_approval", margin=ask)
    return neg, _reply(neg, now, [HINT_CHECKING], with_price=False)


def trader_decision(neg: Negotiation, approved: bool, now: datetime | None = None,
                    decided_by: str = "desk") -> tuple[Negotiation, str]:
    """Approved -> WON at the client's ask. Rejected -> our last offer, sent as final."""
    now = _now(now)
    if neg.status != "TRADER_APPROVAL":
        raise ValueError(f"no trader approval pending (status {neg.status})")
    _audit(neg, "trader_action", f"trader:{decided_by}",
           {"approved": approved, "client_ask": neg.client_ask, "floor": neg.floor, "summary": neg.trader_summary},
           f"Trader {'approved' if approved else 'rejected'} {neg.client_ask:g} pip (floor {neg.floor:g})")
    _log(neg, "trader", now, text="approved" if approved else "rejected",
         intent="trader_approved" if approved else "trader_rejected", margin=neg.client_ask)
    neg.status = "OFFERED"
    if approved:
        _reprice(neg, neg.client_ask, now)
        return neg, _close(neg, True, now)
    _reprice(neg, neg.current_margin, now)   # fresh quote, same margin
    neg.best_price_said = True               # next refusal ends the negotiation
    neg.final_offer = True
    return neg, _reply(neg, now, [HINT_BEST_PRICE])


def sales_reprice(neg: Negotiation, margin: float, by: str, now: datetime | None = None) -> str:
    """Sales forces the margin of the current offer. Hard limits: margin >= MIN_SALES_MARGIN_PIPS,
    and pricing never quotes through the mid (markup clamped at 0). Returns the new client reply."""
    now = _now(now)
    if neg.status != "OFFERED":
        raise ValueError(f"no open offer to re-price (status {neg.status})")
    if margin < MIN_SALES_MARGIN_PIPS:
        raise ValueError(f"margin {margin} is below the minimum {MIN_SALES_MARGIN_PIPS} pip")
    old = neg.current_margin
    neg.sales_override = True
    _reprice(neg, round(margin, 6), now)
    _audit(neg, "sales_action", f"sales:{by}", {"action": "override_margin", "from": old, "to": margin,
                                                 "warnings": neg.breakdown.warnings},
           f"Sales forced the margin from {old:g} to {margin:g} pip")
    return _reply(neg, now)


def handle_message(text: str, client: str) -> dict:
    # TODO(Person B, API step): parse_rfq -> get_constraints -> arbiter.evaluate -> start /
    # on_client_message -> audit. Import agents only through `from agents import ...`.
    raise NotImplementedError("TODO(Person B): handle_message")
