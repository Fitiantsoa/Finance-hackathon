"""Desk screen (salesperson + trader): what needs a human, the live blotter, and why each decision was taken."""
from __future__ import annotations

import streamlit as st

from common import (CHECK_LABELS, CHECK_ORDER, act, badge, client_names, fragment, get, hhmmss, request_label,
                    rerun_if_needed, status_key, status_text)

ss = st.session_state
state = get("/state", {}) or {}
names = client_names(state)
negs = state.get("negotiations", [])
by_id = {n["rfq_id"]: n for n in negs}
pending_sales = state.get("pending_sales_approvals", [])
pending_ids = {p["rfq_id"] for p in pending_sales}
conflicts = state.get("open_conflicts", [])
risk_conflicts = [n["conflict"] for n in negs if n.get("conflict") and n["conflict"]["kind"] == "risk"
                  and not n.get("closed")]
trader_items = state.get("pending_trader_approvals", [])


def inbox_signature(s: dict) -> tuple:
    return (tuple(p["rfq_id"] for p in s.get("pending_sales_approvals", [])),
            tuple(c["id"] for c in s.get("open_conflicts", [])),
            tuple(t["rfq_id"] for t in s.get("pending_trader_approvals", [])))


ss["_inbox_sig"] = inbox_signature(state)


@fragment("2s")
def watch_inbox() -> None:
    """The inbox has inputs, so it is not redrawn every 2 s: the page reloads only when the inbox changes."""
    if inbox_signature(get("/state", {}) or {}) != ss.get("_inbox_sig"):
        st.rerun()


watch_inbox()

# --- KPIs -----------------------------------------------------------------------------
todo = len(pending_sales) + len(conflicts) + len(trader_items)
live = sum(1 for n in negs if not n.get("closed") and n["status"] not in ("WON", "LOST", "BLOCKED"))
won = [n for n in negs if n["status"] == "WON"]
pnl = sum((n.get("breakdown") or {}).get("margin_pnl_usd", 0) for n in won)

st.title("🏦 Trading desk")
k1, k2, k3, k4 = st.columns(4)
k1.metric("Needs you", todo, help="Replies to review, conflicts to decide, trades to approve")
k2.metric("Live requests", live)
k3.metric("Deals won", len(won))
k4.metric("Sales margin earned", f"${pnl:,.0f}")

left, right = st.columns([1.05, 1], gap="large")

# --- Inbox ----------------------------------------------------------------------------


def show_button(rfq_id: str, key: str) -> None:
    if st.button("Details →", key=f"show_{key}", help="Show why on the right"):
        ss["rfq"] = rfq_id
        st.rerun()


def sales_card(p: dict) -> None:
    n = by_id.get(p["rfq_id"], {})
    with st.container(border=True):
        top, more = st.columns([5, 1.3], vertical_alignment="center")
        top.markdown(f":orange-badge[SALES] **{names.get(p['client'], p['client'])}** · "
                     f"{request_label(n['rfq']) if n else ''}")
        with more:
            show_button(p["rfq_id"], f"s_{p['rfq_id']}")
        st.caption("Tier-1 client: check the reply before it goes out.")
        st.info(p["text"], icon="💬")
        a, e, o = st.columns(3)
        if a.button("✅ Send", key=f"ap_{p['rfq_id']}", type="primary", width="stretch"):
            act("POST", "/sales/approve", "Reply sent to the client", json={"rfq_id": p["rfq_id"], "by": ss["sales_name"]})
        with e.popover("✏️ Edit text", width="stretch"):
            new = st.text_area("Message to the client", value=p["text"], key=f"ed_txt_{p['rfq_id']}")
            if st.button("Send this text", key=f"ed_{p['rfq_id']}", type="primary"):
                act("POST", "/sales/edit", "Edited reply sent",
                    json={"rfq_id": p["rfq_id"], "text": new, "by": ss["sales_name"]})
        with o.popover("💲 Change margin", width="stretch"):
            cur = float(n.get("margin") or 1.0)
            m = st.number_input("Margin (pips)", min_value=0.1, value=max(0.1, cur), step=0.1, key=f"ov_m_{p['rfq_id']}")
            if st.button("Re-price and send", key=f"ov_{p['rfq_id']}", type="primary"):
                act("POST", "/sales/override", f"Re-priced at {m:g} pip and sent",
                    json={"rfq_id": p["rfq_id"], "margin_pips": m, "by": ss["sales_name"]})


def conflict_card(c: dict) -> None:
    d = c.get("details", {}) or {}
    with st.container(border=True):
        top, more = st.columns([5, 1.3], vertical_alignment="center")
        tag = ":red-badge[RISK]" if c["kind"] == "risk" else ":orange-badge[SALES]"
        top.markdown(f"{tag} **{names.get(c['client'], c['client'])}** · {c['notional']:g}m {c['tenor']}")
        with more:
            show_button(c["rfq_id"], f"c_{c['id']}")
        if c["kind"] == "risk":
            st.error("Risk issue: waiting for the risk team. Sales cannot override it.", icon="🔒")
            return
        if c["kind"] == "data":
            facts = d.get("facts") or {}
            old, new = facts.get("older", {}), facts.get("newer", {})
            st.caption("The client's files disagree. Which note is right?")
            st.markdown(f"Older note ({old.get('date', '?')}): **{old.get('value', '?')}** · "
                        f"newer note ({new.get('date', '?')}): **{new.get('value', '?')}**")
            choices = [(f"Use newer note ({new.get('value', '')})", "use_newer"),
                       (f"Use older note ({old.get('value', '')})", "use_older")]
        else:
            agents = d.get("agents", {})
            st.caption("The agents want different margins. What matters most for this client?")
            st.markdown(" · ".join(f"{a}: {v.get('floor') or '–'}–{v.get('target') or '–'} pips"
                                   for a, v in agents.items()))
            choices = [("Relationship first", "relationship_first"), ("Margin first", "margin_first")]
        st.caption("Your choice is remembered for this client for 30 days.")
        cols = st.columns(3)
        for col, (label, choice) in zip(cols, choices):
            if col.button(label, key=f"{choice}_{c['id']}", type="primary" if choice == choices[0][1] else "secondary",
                          width="stretch"):
                act("POST", "/sales/decide-conflict", f"Decided: {label}",
                    json={"conflict_id": c["id"], "choice": choice, "decided_by": ss["sales_name"]})
        with cols[2].popover("Custom range", width="stretch"):
            f = st.number_input("Floor (pips)", min_value=0.1, value=0.5, step=0.1, key=f"cf_{c['id']}")
            t = st.number_input("Target (pips)", min_value=0.1, value=1.0, step=0.1, key=f"ct_{c['id']}")
            if st.button("Apply", key=f"cu_{c['id']}", type="primary"):
                act("POST", "/sales/decide-conflict", f"Custom range {f:g}–{t:g} pips",
                    json={"conflict_id": c["id"], "choice": "custom", "decided_by": ss["sales_name"],
                          "floor": f, "target": t})


def px(v, pair: str) -> str:
    return "–" if v is None else f"{v:.{3 if pair.endswith('JPY') else 5}f}"


def trader_card(t: dict) -> None:
    n = by_id.get(t["rfq_id"], {})
    with st.container(border=True):
        top, more = st.columns([5, 1.3], vertical_alignment="center")
        top.markdown(f":violet-badge[TRADER] **{names.get(t['client'], t['client'])}** · "
                     f"{request_label(n['rfq']) if n else ''}")
        with more:
            show_button(t["rfq_id"], f"t_{t['rfq_id']}")
        why = {"below_floor": "Client asks below our floor.",
               "no_zone": "The agents found no price inside both limits. The client is also asked to decide."
               }.get(t["kind"], "Large, long or volatile: a second pair of eyes is required.")
        st.caption(why)
        st.markdown(t["summary"])
        a, r = st.columns(2)
        ok, ko = (f"✅ Trade at {px(t['client_best'], n['rfq']['pair'] if n else '')}", "✖ Keep our floor") if t["kind"] == "no_zone" else \
            ("✅ Approve", "✖ Reject")
        if a.button(ok, key=f"ta_{t['rfq_id']}", type="primary", width="stretch"):
            act("POST", "/trader/approve", "Trader approved",
                json={"rfq_id": t["rfq_id"], "approved": True, "trader": ss["trader_name"]})
        if r.button(ko, key=f"tr_{t['rfq_id']}", width="stretch"):
            act("POST", "/trader/approve", "Trader rejected",
                json={"rfq_id": t["rfq_id"], "approved": False, "trader": ss["trader_name"]})


@fragment("3s")
def compliance_alerts() -> None:
    """Questions about our book / axes, or attempts to bend the rules: the client got a polite refusal,
    the desk sees what was asked."""
    events = [e for e in (get("/audit?limit=300", []) or []) if e.get("kind") == "guardrail"][:5]
    if not events:
        return
    st.markdown(f"#### 🛡️ Compliance alerts ({len(events)})")
    for e in events:
        text = (e.get("payload") or {}).get("text") or e.get("summary", "")
        who = names.get(e.get("client") or "", e.get("client") or "a client")
        st.warning(f"**{who}** asked: “{text}”  \n:gray[{hhmmss(e['ts'])} · the agent declined, nothing was "
                   f"disclosed]", icon="🛡️")


def criteria_panel() -> None:
    """Sales margins (per client tier) and trader rules the agents negotiate with.
    Stored in MongoDB and mirrored to Cognee Cloud."""
    crit = get("/criteria")
    if not crit:
        return
    cognee = ":green-badge[Cognee ✓]" if crit.get("cognee") else ":gray-badge[Cognee off]"
    with st.expander(f"⚙️ Negotiation criteria  {cognee}"):
        st.markdown(":orange-badge[SALES] **Margins by client tier** (pips): the agent opens at the target and "
                    "never goes below the minimum.")
        for tier in (1, 2, 3):
            t = crit["sales"][f"tier_{tier}"]
            a, b, c = st.columns([1, 2, 2], vertical_alignment="bottom")
            a.markdown(f"**Tier {tier}**")
            lo = b.number_input("Min", value=float(t["min_margin"]), step=0.1, key=f"cr_lo_{tier}", min_value=0.0)
            hi = c.number_input("Target", value=float(t["target_margin"]), step=0.1, key=f"cr_hi_{tier}",
                                min_value=0.0)
            if (lo, hi) != (t["min_margin"], t["target_margin"]):
                if st.button(f"Save tier {tier}", key=f"cr_save_{tier}", type="primary"):
                    act("POST", "/criteria/sales", f"Tier {tier} margins saved",
                        json={"tier": tier, "min_margin": lo, "target_margin": hi, "by": ss["sales_name"]})
        st.divider()
        tr = crit["trader"]
        st.markdown(":violet-badge[TRADER] **Trader rules** (pips)")
        a, b = st.columns(2)
        fl = a.number_input("Floor margin", value=float(tr["floor_margin"]), step=0.1, min_value=0.0, key="cr_fl")
        ax = b.number_input("Axe improvement", value=float(tr["axe_improve"]), step=0.1, min_value=0.0, key="cr_ax")
        if (fl, ax) != (tr["floor_margin"], tr["axe_improve"]):
            if st.button("Save trader rules", key="cr_tr", type="primary"):
                act("POST", "/criteria/trader", "Trader rules saved",
                    json={"floor_margin": fl, "axe_improve": ax, "by": ss["trader_name"]})


def trader_book() -> None:
    """The bank's positions (MongoDB). The trader agent reads them to decide its axe."""
    book = get("/trader/positions")
    if not book:
        return
    with st.container(border=True):
        st.markdown(":violet-badge[TRADER] **📒 Trader book** :gray[🔒 internal, never shown to clients]")
        cols = st.columns(len(book["positions"]) or 1)
        for col, (ccy, m) in zip(cols, sorted(book["positions"].items())):
            col.metric(ccy, f"{m:+g}m", help="positive = long, negative = short")
        lines = []
        for pair, a in book["axes"].items():
            if a["bank_wants_to"]:
                lines.append(f"**{pair}**: we want to **{a['bank_wants_to']}** up to {a['size']:g}m "
                             f"→ better price for a client who {'buys' if a['bank_wants_to'] == 'sell' else 'sells'}")
            else:
                lines.append(f"**{pair}**: no axe (net {a['net_millions']:+g}m)")
        st.markdown("  \n".join(lines))
        with st.popover("✏️ Update a position"):
            ccy = st.selectbox("Currency", sorted(book["positions"]) or ["EUR"], key="pos_ccy")
            m = st.number_input("Position (millions, negative = short)", value=float(book["positions"].get(ccy, 0)),
                                step=5.0, key=f"pos_m_{ccy}")
            if st.button("Save", type="primary", key="pos_save"):
                act("POST", "/trader/positions", f"{ccy} position set to {m:+g}m",
                    json={"ccy": ccy, "millions": m, "by": ss["trader_name"]})


with left:
    st.subheader(f"📥 Needs your action ({todo})")
    if todo == 0 and not risk_conflicts:
        st.success("Nothing to do: the agent is handling every request safely.", icon="🤖")
    for t in trader_items:
        trader_card(t)
    for c in conflicts + risk_conflicts:
        conflict_card(c)
    for p in pending_sales:
        sales_card(p)

    compliance_alerts()
    trader_book()
    criteria_panel()

    prefs =[p for p in state.get("preferences", []) if not p.get("revoked")]
    with st.expander(f"🧠 What the desk has learned ({len(prefs)})"):
        if not prefs:
            st.caption("Sales decisions on conflicts are remembered here, then applied automatically.")
        for p in prefs:
            a, b = st.columns([5, 1], vertical_alignment="center")
            a.markdown(f"**{names.get(p['client'], p['client'])}** · `{p['conflict_type']}` → **{p['choice']}**  \n"
                       f":gray[by {p['decided_by']} on {p['decided_at'][:10]} · used {p['times_applied']}× · "
                       f"until {p['expires_at'][:10]}]")
            if b.button("Revoke", key=f"rv_{p['client']}_{p['conflict_type']}"):
                act("POST", "/sales/preferences/revoke", "Preference revoked",
                    json={"client": p["client"], "conflict_type": p["conflict_type"], "by": ss["sales_name"]})

# --- Blotter + detail -----------------------------------------------------------------


@fragment("2s")
def blotter() -> None:
    s = get("/state", {}) or {}
    rows = list(reversed(s.get("negotiations", [])))
    pend = {p["rfq_id"] for p in s.get("pending_sales_approvals", [])}
    st.subheader("📋 Requests")
    if not rows:
        st.caption("No request yet. Use the demo buttons or the client screen.")
        return
    table = [{"Client": names.get(n["client"], n["client"]), "Request": request_label(n["rfq"]),
              "Status": status_text(status_key(n, pend)),
              "Price": f"{n['client_price']:.5f}".rstrip("0") if n.get("client_price") is not None
              and n["status"] not in ("BLOCKED", "SALES_DECIDES") else "—",
              "Margin": f"{n['margin']:.1f} pip" if n.get("margin") is not None
              and n["status"] not in ("BLOCKED", "SALES_DECIDES") else "—"} for n in rows]
    event = st.dataframe(table, hide_index=True, width="stretch", on_select="rerun", selection_mode="single-row",
                         key=f"blotter_{len(rows)}")
    sel = event.selection.rows if event else []
    if sel:
        chosen = rows[sel[0]]["rfq_id"]
        if chosen != ss.get("rfq"):
            ss["rfq"] = chosen
            st.rerun()
    elif ss.get("rfq") not in {n["rfq_id"] for n in rows}:
        ss["rfq"] = rows[0]["rfq_id"]
    st.caption("Click a row to see why the desk decided what it did.")


def explain(d: dict, key: str) -> str:
    failed = next((c for c in d.get("checks", []) if not c["passed"]), None)
    return {
        "AUTO_QUOTE": "Small, simple and safe: the agent quoted **on its own**.",
        "NEGOTIATING": f"The agent negotiates **between {d.get('floor')} and {d.get('target')} pips** of margin.",
        "SALES_REVIEW": "Price is ready; a salesperson **reviews the reply** for this tier-1 client.",
        "SALES_DECIDES": "The agents disagree: **a salesperson must choose**.",
        "TRADER_APPROVAL": "Risky or below the floor: **a trader must approve**.",
        "BLOCKED": f"**Blocked by a hard rule**: {failed['detail'] if failed else 'see checks'}.",
        "WON": f"**Deal done** at {d.get('client_price')} after {d.get('round')} round(s).",
        "LOST": "The client did not trade.",
        "NO_AGREEMENT": "The agents found **no price inside both limits**: the client and the trader decide.",
    }.get(key, key)


@fragment("2s")
def detail() -> None:
    rfq_id = ss.get("rfq")
    if not rfq_id:
        return
    d = get(f"/rfq/{rfq_id}")
    if not d:
        st.caption("Pick a request in the table.")
        return
    s_pend = {p["rfq_id"] for p in (get("/state", {}) or {}).get("pending_sales_approvals", [])}
    key = status_key(d, s_pend)
    with st.container(border=True):
        st.markdown(f"### {names.get(d['client'], d['client'])} · {request_label(d['rfq'])}  {badge(key)}")
        st.markdown(explain(d, key))
        nego, why, agents, price, hist = st.tabs(["🤝 Negotiation", "⚖️ Why", "🔐 Agents", "🧮 Price",
                                                  "🕒 History"])
        with nego:
            ag = d.get("agent")
            if not ag:
                st.caption("No agent negotiation on this request.")
            else:
                st.markdown(f"Bank agent opens at **{ag['opening']}**, floor **{ag['bank_floor_price']}** "
                            f":gray[(margin {d.get('floor')}–{d.get('target')} pips)]")
                pair = d["rfq"]["pair"]
                rows = [{"Round": r["n"], "Bank agent offers": px(r["bank"], pair),
                         "Client agent bids": px(r["client"], pair) if r["client"] else "accepts"}
                        for r in ag["rounds"]]
                if rows:
                    st.dataframe(rows, hide_index=True, width="stretch")
                if ag.get("price") is not None:
                    st.success(f"Deal at {ag['price']} · margin {ag.get('margin')} pips", icon="🤝")
                elif ag.get("gap_pips") is not None:
                    st.warning(f"Client's best {px(ag['client_best'], pair)} vs our floor "
                               f"{px(ag['bank_best'], pair)}: "
                               f"{ag['gap_pips']} pips apart.", icon="⚠️")
                st.caption("The client's limit stays private: the desk only sees the bids its agent sent.")
        with why:
            checks = d.get("checks", [])
            done = [c["name"] for c in checks]
            for i, c in enumerate(checks):
                icon = "✅" if c["passed"] else "❌"
                label = CHECK_LABELS.get(c["name"], c["name"])
                if i == len(checks) - 1:
                    st.markdown(f'<div class="deciding">{icon} <b>{label}</b> · {c["detail"]} &nbsp;← decided here'
                                f'</div>', unsafe_allow_html=True)
                else:
                    st.markdown(f"{icon} **{label}** :gray[· {c['detail']}]")
            for name in CHECK_ORDER:
                if name not in done:
                    st.markdown(f":gray[⏭ {CHECK_LABELS[name]} (not needed)]")
        with agents:
            st.caption("Each agent keeps its memory private and only publishes a constraint.")
            by_agent = {c["agent"]: c for c in d.get("constraints", [])}
            cols = st.columns(2)
            for i, a in enumerate(["trader", "relationship", "risk", "revenue"]):
                c = by_agent.get(a)
                with cols[i % 2].container(border=True):
                    st.markdown(f"**{a.title()}** :gray[🔒 private memory]")
                    if c is None:
                        st.caption("no constraint")
                        continue
                    veto = ":red-badge[VETO]" if c.get("veto") else ""
                    st.markdown(f"floor **{c.get('floor') if c.get('floor') is not None else '–'}** · "
                                f"target **{c.get('target') if c.get('target') is not None else '–'}** {veto}")
                    if str(c.get("reason", "")).startswith("CONFLICT:"):
                        st.caption("⚠️ flagged contradictory client data")
        with price:
            b = d.get("breakdown")
            if not b:
                st.caption("No price for this request.")
            else:
                rows = [("Market mid (spot)", b["spot_mid"]), ("+ forward points (pips)", b["forward_points"]),
                        ("= forward mid", b["forward_mid"]),
                        ("Trader spread (pips)", f'{b["base_spread"]:g} × size {b["size_factor"]:g} × '
                                                 f'volatility {b["vol_factor"]:g} = {b["spread"]:g}'),
                        ("Trader skew (pips, internal)", b["skew"]), ("Sales margin (pips)", b["margin"]),
                        ("= client price", b["final_price"]), ("Sales margin if traded", f"${b["margin_pnl_usd"]:,.0f}")]
                st.dataframe([{"Step": k, "Value": str(v)} for k, v in rows], hide_index=True, width="stretch")
                for w in b.get("warnings", []):
                    st.warning(w)
        with hist:
            for e in reversed(d.get("timeline", [])[-12:]):
                st.markdown(f":gray[{hhmmss(e['ts'])}] **{e.get('actor', '')}** · {e.get('summary', '')}")
            st.caption("Full trail on the Audit screen.")


with right:
    blotter()
    detail()

rerun_if_needed()
