"""Deterministic arbiter: the automated desk head. Owner: Person B.

Takes the constraints published by the private agents and the client profile, and decides
what happens next. Plain Python, no LLM: "AI talks, code decides".

Checks run in this order and stop at the first that decides:
  1 KYC  2 restricted currency  3 agent veto  4 credit exposure  5 data conflict
  6 agent disagreement  7 four-eyes (trader approval)  8 auto-quote  9 negotiate

Client profile = one entry of data/clients.json: status, tier, credit_limit, credit_used
(credit in millions of USD of exposure), optional auto_quote_limit (millions).

Internal only: reasons, checks, constraints, floor, target and skew never go to the client,
and the skew never goes to the negotiator either (it is kept out of Decision.reasons).
"""
from __future__ import annotations

import re

from pydantic import BaseModel, Field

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

CONFLICT_PREFIX = "CONFLICT:"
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


def stored_sales_preference(client: str, conflict_type: str) -> str | None:
    """>>> HOOK for step 5: how sales resolved this kind of conflict for this client before.
    Will return the stored choice (e.g. 'relationship_first'); for now always None."""
    return None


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
    checks: list[Check] = []
    result = ArbiterResult(decision=Decision(rfq_id=rfq.id, status=DecisionStatus.BLOCKED))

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

    # 5. Data conflict flagged by the agents
    conflicts = [c for c in _by_priority(constraints) if (c.reason or "").startswith(CONFLICT_PREFIX)]
    if conflicts:
        reasons = [f"{c.agent}: {c.reason[len(CONFLICT_PREFIX):].strip()}" for c in conflicts]
        checks.append(Check(name="data_conflict", passed=False, detail="; ".join(reasons)))
        return finish(DecisionStatus.SALES_DECIDES, ["Contradictory client data, sales must decide"] + reasons)
    checks.append(Check(name="data_conflict", passed=True, detail="no conflict flagged"))

    # 6. Agent disagreement (zone of agreement)
    floor, target, floor_c, target_c = _zone(constraints, tier)
    result.floor, result.target = floor, target
    if floor > target:
        conflict_type = f"{floor_c.agent}_vs_{target_c.agent}"
        preference = stored_sales_preference(rfq.client, conflict_type)   # >>> HOOK (step 5)
        if preference is None:
            views = [f"{c.agent} floor {_fmt(c.floor)} / target {_fmt(c.target)} pips"
                     for c in _by_priority(constraints) if c.floor is not None or c.target is not None]
            reason = f"Agents disagree: floor {floor:g} > target {target:g} pips ({conflict_type})"
            checks.append(Check(name="agent_disagreement", passed=False, detail=f"{reason}: " + "; ".join(views)))
            return finish(DecisionStatus.SALES_DECIDES, [reason] + views)
        # Step 5 will apply the stored preference here and continue.
    checks.append(Check(name="agent_disagreement", passed=True, detail=f"range {floor:g} to {target:g} pips"))

    # Price at the target margin (needed for the four-eyes warning check and every quote below).
    skew = parse_skew(constraints)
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
