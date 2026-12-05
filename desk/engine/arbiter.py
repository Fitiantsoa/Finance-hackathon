"""Deterministic arbiter: the automated desk head. Owner: Person B.

Takes the constraints published by the private agents and the client profile, and decides
what happens next. Plain Python, no LLM: "AI talks, code decides".

Checks run in this order and stop at the first that decides:
  1 KYC  2 restricted currency  3 agent veto  4 credit exposure  5 data conflict
  6 agent disagreement  7 four-eyes (trader approval)  8 auto-quote  9 negotiate
At 5 and 6 a conflict is resolved by a stored sales preference when one applies
(engine/conflicts.py), escalated to sales otherwise; risk conflicts are blocked.

Client profile = one entry of data/clients.json: status, tier, credit_limit, credit_used
(credit in millions of USD of exposure), optional auto_quote_limit (millions).

Internal only: reasons, checks, constraints, floor, target and skew never go to the client,
and the skew never goes to the negotiator either (it is kept out of Decision.reasons).
"""
from __future__ import annotations

import re

from pydantic import BaseModel, Field

from engine import audit
from engine import conflicts as conflict_store
from engine.conflicts import PENDING_RISK_REVIEW, Conflict
from engine.pricing import PriceBreakdown, build_price, load_market
from shared.contracts import RFQ, Constraint, Decision, DecisionStatus

# --- Demo constants -------------------------------------------------------------------

RESTRICTED_CURRENCIES = {"RUB", "IRR", "KPW"}

# Credit exposure = notional (in USD) * tenor factor: on default the bank loses the market
# move until the exchange date, not the whole notional.
EXPOSURE_FACTOR_BY_TENOR: dict[str, float] = {"SPOT": 0.02, "1W": 0.02, "1M": 0.03, "3M": 0.05, "1Y": 0.10}

# Margin range (floor, target) in pips used when no agent gives one.
DEFAULT_MARGIN_BY_TIER: dict[int, tuple[float, float]] = {1: (0.2, 0.8), 2: (0.5, 1.5), 3: (1.0, 2.5)}

# Four-eyes principle: a human trader must validate above these.
FOUR_EYES_MAX_NOTIONAL = 50.0          # millions, strictly above -> approval
FOUR_EYES_TENORS = {"1Y"}
FOUR_EYES_VOL_REGIMES = {"high"}

# Auto-quote: the system answers alone only inside these.
DEFAULT_AUTO_QUOTE_LIMIT_BY_TIER: dict[int, float] = {1: 10.0, 2: 5.0, 3: 1.0}   # millions
AUTO_QUOTE_TENORS = {"SPOT", "1W", "1M"}
AUTO_QUOTE_VOL_REGIMES = {"normal"}

# When one agent's view must win in a summary or tie-break, earlier wins.
AGENT_PRIORITY = ["risk", "trader", "revenue", "relationship"]

SKEW_RE = re.compile(r"^\s*SKEW:\s*([+-]?\d+(?:\.\d+)?)")


class Check(BaseModel):
    name: str
    passed: bool
    detail: str


class ArbiterResult(BaseModel):
    """Internal result for the sales and trader views. Never sent to the client."""
    decision: Decision
    floor: float | None = None
    target: float | None = None
    skew: float = Field(0.0, description="INTERNAL: trader axe in pips, never shown to client or negotiator")
    exposure: float | None = Field(None, description="credit exposure of this RFQ, millions of USD")
    breakdown: PriceBreakdown | None = None
    checks: list[Check] = Field(default_factory=list)
    conflict: Conflict | None = None     # attached when sales must decide (or a preference resolved it)
    vol_regime: str = "normal"


# --- Helpers --------------------------------------------------------------------------

def _priority(agent: str) -> int:
    return AGENT_PRIORITY.index(agent) if agent in AGENT_PRIORITY else len(AGENT_PRIORITY)


def _by_priority(constraints: list[Constraint]) -> list[Constraint]:
    return sorted(constraints, key=lambda c: _priority(c.agent))


def parse_skew(constraints: list[Constraint]) -> float:
    """Trader axe: a trader reason like 'SKEW:+0.4 axed to sell EUR'. Positive = better for the client."""
    for c in constraints:
        if c.agent == "trader":
            m = SKEW_RE.match(c.reason or "")
            if m:
                return float(m.group(1))
    return 0.0


def _public_reason(c: Constraint) -> str:
    """Reason text safe for Decision.reasons (which the negotiator receives): no skew."""
    return f"{c.agent}: trader axe (internal)" if SKEW_RE.match(c.reason or "") else f"{c.agent}: {c.reason}"


def notional_usd(rfq: RFQ) -> float:
    """Notional in millions of USD (the notional is in the pair's first currency)."""
    base = rfq.pair[:3]
    if base == "USD":
        return rfq.notional
    pairs = load_market()["pairs"]
    if f"{base}USD" in pairs:
        return rfq.notional * pairs[f"{base}USD"]["spot_mid"]
    raise ValueError(f"no USD conversion for {base}")


def credit_exposure(rfq: RFQ) -> float:
    return notional_usd(rfq) * EXPOSURE_FACTOR_BY_TENOR[rfq.tenor]


def _zone(constraints: list[Constraint], tier: int) -> tuple[float, float, Constraint | None, Constraint | None]:
    """Zone of agreement: floor = max of agent floors, target = min of agent targets.
    Returns (floor, target, agent setting the floor, agent setting the target)."""
    floors = [c for c in constraints if c.floor is not None]
    targets = [c for c in constraints if c.target is not None]
    # On ties, the higher-priority agent is the one named.
    floor_c = max(floors, key=lambda c: (c.floor, -_priority(c.agent))) if floors else None
    target_c = min(targets, key=lambda c: (c.target, _priority(c.agent))) if targets else None
    tier_floor, tier_target = DEFAULT_MARGIN_BY_TIER.get(tier, DEFAULT_MARGIN_BY_TIER[3])
    floor = floor_c.floor if floor_c else None
    target = target_c.target if target_c else None
    # A missing side falls back to the tier default, but a default never creates a conflict
    # on its own: it is moved to meet the agent's value.
    if floor is None:
        floor = tier_floor if target is None else min(tier_floor, target)
    if target is None:
        target = max(tier_target, floor)
    return floor, target, floor_c, target_c


def _fmt(x: float | None) -> str:
    return "none" if x is None else f"{x:g}"


# --- Main -----------------------------------------------------------------------------

def evaluate(rfq: RFQ, constraints: list[Constraint], client_profile: dict | None,
             vol_regime: str = "normal") -> ArbiterResult:
    audit.log_event("constraints", rfq.id, "system", {"constraints": constraints},
                    f"{len(constraints)} agent constraints received", client=rfq.client)
    result = _evaluate(rfq, constraints, client_profile, vol_regime)
    _audit_result(rfq, result)
    return result


def _audit_result(rfq: RFQ, result: ArbiterResult) -> None:
    """checks, conflict, preference_applied, decision (internal data: audit trail only)."""
    log = lambda kind, payload, summary: audit.log_event(kind, rfq.id, "system", payload, summary,  # noqa: E731
                                                         client=rfq.client)
    log("checks", {"checks": result.checks},
        "Checks: " + ", ".join(f"{c.name} {'ok' if c.passed else 'X'}" for c in result.checks))
    if result.conflict is not None:
        c = result.conflict
        log("conflict", c, f"Conflict {c.conflict_type} ({c.kind}): {c.status}")
        if c.status == "auto_resolved":
            applied = next((r for r in result.decision.reasons if r.startswith("Applied sales preference")), "")
            log("preference_applied", {"conflict_type": c.conflict_type, "reason": applied}, applied)
    rng = f", range {result.floor:g}-{result.target:g} pips" if result.floor is not None and result.target is not None else ""
    log("decision", {"decision": result.decision, "floor": result.floor, "target": result.target,
                     "skew": result.skew, "exposure": result.exposure, "breakdown": result.breakdown},
        f"Arbiter: {result.decision.status.value}{rng}")


def _evaluate(rfq: RFQ, constraints: list[Constraint], client_profile: dict | None,
              vol_regime: str = "normal") -> ArbiterResult:
    checks: list[Check] = []
    result = ArbiterResult(decision=Decision(rfq_id=rfq.id, status=DecisionStatus.BLOCKED), vol_regime=vol_regime)

    def finish(status: DecisionStatus, reasons: list[str], price: float | None = None) -> ArbiterResult:
        result.decision = Decision(rfq_id=rfq.id, status=status, price=price, reasons=reasons)
        result.checks = checks   # assigned at the end: Pydantic copies lists passed at construction
        return result

    # 1. KYC
    status = (client_profile or {}).get("status")
    if client_profile is None or status != "active":
        detail = "client not in clients.json" if client_profile is None else f"status is {status!r}"
        checks.append(Check(name="kyc", passed=False, detail=detail))
        return finish(DecisionStatus.BLOCKED, ["Client not onboarded (KYC)"])
    checks.append(Check(name="kyc", passed=True, detail="client active"))
    tier = int(client_profile.get("tier", 3))

    # 2. Restricted currencies
    restricted = sorted({rfq.pair[:3], rfq.pair[3:]} & RESTRICTED_CURRENCIES)
    if restricted:
        checks.append(Check(name="restricted_currency", passed=False, detail=", ".join(restricted)))
        return finish(DecisionStatus.BLOCKED, ["Restricted currency"])
    checks.append(Check(name="restricted_currency", passed=True, detail=f"{rfq.pair} allowed"))

    # 3. Agent vetoes
    vetoes = [c for c in _by_priority(constraints) if c.veto]
    if vetoes:
        reasons = [_public_reason(c) for c in vetoes]
        checks.append(Check(name="agent_veto", passed=False, detail="; ".join(reasons)))
        return finish(DecisionStatus.BLOCKED, reasons)
    checks.append(Check(name="agent_veto", passed=True, detail="no veto"))

    # 4. Credit exposure
    exposure = credit_exposure(rfq)
    result.exposure = round(exposure, 4)
    limit = float(client_profile.get("credit_limit", 0))
    used = float(client_profile.get("credit_used", 0))
    if used + exposure > limit:
        reason = f"Credit: exposure {exposure:.1f}m would exceed limit {limit:.1f}m, {used:.1f}m already used"
        checks.append(Check(name="credit", passed=False, detail=reason))
        return finish(DecisionStatus.BLOCKED, [reason])
    checks.append(Check(name="credit", passed=True,
                        detail=f"exposure {exposure:.2f}m + used {used:.2f}m <= limit {limit:.2f}m"))

    # 5 and 6: conflicts. Sales decides commercial / data conflicts (or a stored preference
    # does), risk conflicts are blocked. Earlier checks (KYC, restricted, veto, credit) always ran.
    conflict = conflict_store.build_conflict(rfq, constraints)
    result.conflict = conflict
    applied_reason: str | None = None
    pref_range: tuple[float, float] | None = None

    def handle(conflict: Conflict, check_name: str, reasons: list[str]) -> ArbiterResult | None:
        """Returns a final result, or None when a stored preference resolved the conflict."""
        nonlocal applied_reason, pref_range
        checks.append(Check(name=check_name, passed=False, detail="; ".join(reasons)))
        if conflict.kind == "risk":
            conflict.status = "blocked"
            checks.append(Check(name="sales_preference", passed=False,
                                detail="not applied: risk conflicts need a risk review"))
            return finish(DecisionStatus.BLOCKED, [PENDING_RISK_REVIEW] + reasons)
        pref, why = conflict_store.find_preference_with_reason(rfq.client, conflict.conflict_type,
                                                               rfq.notional, rfq.tenor)
        if pref is not None:
            try:
                pref_range = conflict_store.range_for_choice(conflict, pref.choice, pref.floor, pref.target)
            except ValueError as exc:
                pref, why = None, f"Stored preference not applied: {exc}"
        if pref is None:
            checks.append(Check(name="sales_preference", passed=False, detail=f"not applied: {why}"))
            extra = [why] if why.startswith("Stored preference not applied") else []
            return finish(DecisionStatus.SALES_DECIDES, reasons + extra)
        conflict_store.mark_applied(pref)
        conflict.status = "auto_resolved"
        applied_reason = why
        checks.append(Check(name="sales_preference", passed=True,
                            detail=f"applied: {why}, range {pref_range[0]:g} to {pref_range[1]:g} pips"))
        return None

    # 5. Data conflict flagged by the agents
    if conflict is not None and conflict.origin == "data":
        texts = conflict.details.get("all", {})
        reasons = ["Contradictory client data, sales must decide"] + [f"{a}: {t}" for a, t in texts.items()]
        done = handle(conflict, "data_conflict", reasons)
        if done is not None:
            return done
    else:
        checks.append(Check(name="data_conflict", passed=True, detail="no conflict flagged"))

    # 6. Agent disagreement (zone of agreement)
    if pref_range is not None:
        floor, target = pref_range
        checks.append(Check(name="agent_disagreement", passed=True,
                            detail=f"range {floor:g} to {target:g} pips from the sales preference"))
    else:
        floor, target, floor_c, target_c = _zone(constraints, tier)
        result.floor, result.target = floor, target
        if conflict is not None and conflict.origin == "commercial":
            views = [f"{c.agent} floor {_fmt(c.floor)} / target {_fmt(c.target)} pips"
                     for c in _by_priority(constraints) if c.floor is not None or c.target is not None]
            reason = f"Agents disagree: floor {floor:g} > target {target:g} pips ({conflict.conflict_type})"
            done = handle(conflict, "agent_disagreement", [reason] + views)
            if done is not None:
                return done
            floor, target = pref_range
        else:
            checks.append(Check(name="agent_disagreement", passed=True, detail=f"range {floor:g} to {target:g} pips"))

    _price_and_route(rfq, constraints, client_profile, vol_regime, floor, target, result, checks,
                     [applied_reason] if applied_reason else [])
    return result


def _price_and_route(rfq: RFQ, constraints: list[Constraint] | None, client_profile: dict, vol_regime: str,
                     floor: float, target: float, result: ArbiterResult, checks: list[Check],
                     extra_reasons: list[str]) -> None:
    """Checks 7 to 9 with a known range: four-eyes, auto-quote, negotiate. Fills `result`."""
    result.floor, result.target = floor, target
    tier = int(client_profile.get("tier", 3))

    def finish(status: DecisionStatus, reasons: list[str], price: float | None = None) -> None:
        result.decision = Decision(rfq_id=rfq.id, status=status, price=price, reasons=extra_reasons + reasons)
        result.checks = checks

    # Price at the target margin (needed for the four-eyes warning check and every quote below).
    skew = parse_skew(constraints) if constraints is not None else result.skew
    result.skew = skew
    breakdown = build_price(rfq, margin_pips=target, skew_pips=skew, vol_regime=vol_regime)
    result.breakdown = breakdown

    # 7. Four-eyes: mandatory trader approval
    triggers = []
    if rfq.notional > FOUR_EYES_MAX_NOTIONAL:
        triggers.append(f"notional {rfq.notional:g}m > {FOUR_EYES_MAX_NOTIONAL:g}m")
    if rfq.tenor in FOUR_EYES_TENORS:
        triggers.append(f"tenor {rfq.tenor}")
    if vol_regime in FOUR_EYES_VOL_REGIMES:
        triggers.append(f"{vol_regime} volatility")
    if breakdown.warnings:
        triggers.append("pricing warning (markup clamped at zero)")
    if triggers:
        name = client_profile.get("name", rfq.client)
        summary = (f"Approve {rfq.side} {rfq.notional:g}m {rfq.pair} {rfq.tenor} for {name} at "
                   f"{breakdown.final_price} (margin {target:g} pip): " + ", ".join(triggers))
        checks.append(Check(name="four_eyes", passed=False, detail=", ".join(triggers)))
        return finish(DecisionStatus.TRADER_APPROVAL, [summary], breakdown.final_price)
    checks.append(Check(name="four_eyes", passed=True, detail="no approval trigger"))

    # 8. Auto-quote
    auto_limit = float(client_profile.get("auto_quote_limit", DEFAULT_AUTO_QUOTE_LIMIT_BY_TIER.get(tier, 1.0)))
    blockers = []
    if rfq.notional > auto_limit:
        blockers.append(f"notional {rfq.notional:g}m > auto-quote limit {auto_limit:g}m")
    if rfq.tenor not in AUTO_QUOTE_TENORS:
        blockers.append(f"tenor {rfq.tenor} not auto-quoted")
    if vol_regime not in AUTO_QUOTE_VOL_REGIMES:
        blockers.append(f"{vol_regime} volatility")
    if not blockers:
        checks.append(Check(name="auto_quote", passed=True,
                            detail=f"within auto-quote limit {auto_limit:g}m, {rfq.tenor}, normal market"))
        return finish(DecisionStatus.AUTO_QUOTE, [f"Auto-quoted at target margin {target:g} pip"],
                      breakdown.final_price)
    checks.append(Check(name="auto_quote", passed=False, detail="; ".join(blockers)))

    # 9. Negotiate inside the range, first offer at target
    checks.append(Check(name="negotiate", passed=True, detail=f"range {floor:g} to {target:g} pips, first offer at target"))
    return finish(DecisionStatus.NEGOTIATING,
                  [f"Negotiate between {floor:g} and {target:g} pips margin, first offer at {target:g}"],
                  breakdown.final_price)


def continue_with_range(rfq: RFQ, prior: ArbiterResult, floor: float, target: float,
                        client_profile: dict) -> ArbiterResult:
    """After a sales decision: keep the checks already run, then run four-eyes / auto-quote /
    negotiate with the decided range. The skew and volatility regime come from `prior`."""
    checks = [c for c in prior.checks if c.name not in ("four_eyes", "auto_quote", "negotiate")]
    checks.append(Check(name="sales_decision", passed=True, detail=f"sales decided range {floor:g} to {target:g} pips"))
    result = ArbiterResult(decision=prior.decision, skew=prior.skew, exposure=prior.exposure,
                           conflict=prior.conflict, vol_regime=prior.vol_regime)
    _price_and_route(rfq, None, client_profile, prior.vol_regime, floor, target, result, checks,
                     [f"Sales decided range {floor:g} to {target:g} pips"])
    _audit_result(rfq, result)
    return result
