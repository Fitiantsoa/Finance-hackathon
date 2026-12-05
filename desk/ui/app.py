"""Streamlit UI for the demo: client | desk (sales + trader) | behind the scenes. Owner: Person B.

Run from desk/:  streamlit run ui/app.py        (the API must be running: uvicorn api.main:app --reload)

The UI only calls the API (API_URL, default http://localhost:8000). No engine imports, no business logic.
"""
from __future__ import annotations

import html
import os
from datetime import datetime
from typing import Any

import requests
import streamlit as st

API_URL = os.getenv("API_URL", "http://localhost:8000").rstrip("/")
REFRESH = "2s"

st.set_page_config(layout="wide", page_title="Agentic Sales-Trader Desk")

STATUS_COLORS = {
    "AUTO_QUOTE": "#1e8e3e", "NEGOTIATING": "#1a73e8", "SALES_DECIDES": "#e37400", "TRADER_APPROVAL": "#e37400",
    "BLOCKED": "#d93025", "WON": "#1e8e3e", "LOST": "#80868b",
}
KIND_COLORS = {"commercial": "#1a73e8", "data": "#e37400", "risk": "#d93025"}
CHECK_LABELS = {
    "kyc": "KYC (client onboarded)", "restricted_currency": "Restricted currency", "agent_veto": "Agent veto",
    "credit": "Credit exposure", "data_conflict": "Data conflict", "sales_preference": "Learned sales preference",
    "agent_disagreement": "Agents agree on a range", "sales_decision": "Sales decision",
    "four_eyes": "Four-eyes (trader approval)", "auto_quote": "Auto-quote allowed", "negotiate": "Negotiate",
}
CHECK_ORDER = ["kyc", "restricted_currency", "agent_veto", "credit", "data_conflict", "agent_disagreement",
               "four_eyes", "auto_quote", "negotiate"]
AGENTS = ["trader", "relationship", "risk", "revenue"]

st.markdown("""
<style>
html, body, [class*="css"], .stMarkdown, .stButton button, .stTextInput input { font-size: 18px; }
h1 { font-size: 2.1rem !important; margin-bottom: 0 !important; }
.badge { display: inline-block; padding: 2px 10px; border-radius: 12px; color: white; font-size: 0.8em;
         font-weight: 600; letter-spacing: 0.02em; }
.bubble { padding: 8px 12px; border-radius: 14px; margin: 4px 0; max-width: 85%; line-height: 1.35; }
.bank { background: #eef3fb; color: #1f1f1f; margin-right: auto; }
.client { background: #1a73e8; color: white; margin-left: auto; text-align: right; }
.row { display: flex; }
.price { font-weight: 700; }
.small { color: #5f6368; font-size: 0.8em; }
.card { border: 1px solid #dadce0; border-radius: 10px; padding: 8px 12px; margin-bottom: 8px; }
.deciding { background: #fff8e1; border-left: 4px solid #e37400; padding-left: 8px; }
.client .small { color: rgba(255,255,255,0.85); }
header[data-testid="stHeader"], [data-testid="stToolbar"] { display: none; }
.block-container { padding-top: 1.2rem !important; padding-bottom: 1rem !important; }
h3 { font-size: 1.55rem !important; padding: 0.2rem 0 0.4rem !important; }
h4 { font-size: 1.15rem !important; padding: 0.6rem 0 0.2rem !important; }
hr { margin: 0.6rem 0 !important; }
button[kind="primary"], [data-testid="stBaseButton-primary"] { background: #1e8e3e !important;
  border-color: #1e8e3e !important; color: white !important; }
table td, table th { padding: 4px 6px !important; }
.badge { white-space: nowrap; }
</style>
""", unsafe_allow_html=True)

ss = st.session_state
ss.setdefault("client", "brightmoor")
ss.setdefault("rfq", None)
ss.setdefault("scenario_step", {})
ss.setdefault("sales_name", "anna")
ss.setdefault("trader_name", "tom")


# --- API helpers ----------------------------------------------------------------------

def api(method: str, path: str, **kw) -> tuple[bool, Any]:
    """(ok, json or error message). Never raises."""
    try:
        r = requests.request(method, f"{API_URL}{path}", timeout=8, **kw)
    except requests.RequestException:
        return False, "API unreachable"
    try:
        data = r.json()
    except ValueError:
        data = r.text
    if r.status_code >= 400:
        return False, data.get("detail", data) if isinstance(data, dict) else data
    return True, data


def get(path: str, default: Any = None) -> Any:
    ok, data = api("GET", path)
    return data if ok else default


def act(method: str, path: str, ok_msg: str, **kw) -> Any:
    """Button action: call the API, toast the result, rerun the whole app."""
    ok, data = api(method, path, **kw)
    if ok:
        st.toast(ok_msg, icon="✅")
    else:
        st.toast(f"{data}", icon="⚠️")
    ss["_rerun"] = True
    return data if ok else None


def badge(text: str, color: str | None = None) -> str:
    color = color or STATUS_COLORS.get(text, "#5f6368")
    return f'<span class="badge" style="background:{color}">{html.escape(text.replace("_", " "))}</span>'


def display_status(n: dict) -> str:
    """OFFERED is shown as AUTO_QUOTE (first firm quote) or NEGOTIATING."""
    if n["status"] != "OFFERED":
        return n["status"]
    last = n["checks"][-1]["name"] if n.get("checks") else ""
    return "AUTO_QUOTE" if last == "auto_quote" and n.get("round", 0) == 0 else "NEGOTIATING"


def request_label(rfq: dict) -> str:
    return f'{rfq["notional"]:g}m {rfq["pair"]} {rfq["tenor"]} {rfq["side"]}'


def hhmmss(ts: str) -> str:
    try:
        return datetime.fromisoformat(ts).strftime("%H:%M:%S")
    except (TypeError, ValueError):
        return ts or ""


def fmt(x: Any, nd: int = 2) -> str:
    if x is None:
        return "—"
    return f"{x:g}" if isinstance(x, (int, float)) and nd is None else (f"{x:.{nd}f}" if isinstance(x, float) else str(x))


def fragment(run_every: str | None = None):
    """st.fragment when available (auto-refresh), else a plain function (manual Refresh button)."""
    if hasattr(st, "fragment"):
        return st.fragment(run_every=run_every)
    return lambda f: f


# --- Top bar --------------------------------------------------------------------------

health = get("/health")
if health is None:
    st.title("Agentic Sales-Trader Desk")
    st.error("The API is not reachable. Start the API: `uvicorn api.main:app --reload` (from desk/), then refresh.")
    st.stop()

state = get("/state", {}) or {}
scenarios = get("/demo/scenarios", {}) or {}

top_l, top_r = st.columns([2.2, 1.8])
with top_l:
    st.title("Agentic Sales-Trader Desk")
    st.markdown("**AI talks, code decides.** The agent acts alone when it is safe, humans stay in charge "
                "when it matters, and every decision is explained.")
with top_r:
    agents_badge = badge(f'agents: {health["agents"]}', "#1e8e3e" if health["agents"] == "real" else "#5f6368")
    mongo_badge = badge(f'MongoDB: {health["mongodb"]}', "#1e8e3e" if health["mongodb"] == "connected" else "#e37400")
    regime = state.get("vol_regime", "normal")
    st.markdown(f"{agents_badge} &nbsp; {mongo_badge} &nbsp; "
                f"{badge('market: ' + regime, '#d93025' if regime == 'high' else '#1e8e3e')}", unsafe_allow_html=True)
    c1, c2, c3 = st.columns([1.4, 1, 1])
    high = c1.toggle("High volatility", value=(regime == "high"))
    if high != (regime == "high"):
        act("POST", "/market/regime", f"Market regime: {'high' if high else 'normal'}",
            json={"regime": "high" if high else "normal"})
    if c2.button("Reset", help="Clears negotiations, queues, chats and credit usage. Keeps preferences and audit."):
        act("POST", "/reset", "Demo reset (preferences and audit kept)")
        ss["scenario_step"], ss["rfq"] = {}, None
    if c3.button("Full reset", help="Also clears learned preferences and archives the audit trail."):
        act("POST", "/reset?full=true", "Full reset")
        ss["scenario_step"], ss["rfq"] = {}, None

if scenarios:
    cols = st.columns(len(scenarios))
    for col, (key, sc) in zip(cols, scenarios.items()):
        n, name = key.split("_", 1)
        done = ss["scenario_step"].get(key, 0)
        total = len(sc["messages"])
        label = f"{n}. {name.replace('_', ' ').title()} - next message ({min(done + 1, total)}/{total})"
        if col.button(label, key=f"sc_{key}", disabled=done >= total, help=sc.get("description"),
                      width="stretch"):
            out = act("POST", f"/demo/scenarios/{n}/next", f"Scenario {n}: message {done + 1} sent")
            if out is not None:
                ss["scenario_step"][key] = out["step"]
                ss["client"] = out["client"]
                if out.get("rfq_id"):
                    ss["rfq"] = out["rfq_id"]

if ss.pop("_rerun", False):
    st.rerun()

st.divider()
col_client, col_desk, col_back = st.columns([1, 1.2, 1.2], gap="large")


# --- 1. Client ------------------------------------------------------------------------

def client_chat(client: str) -> None:
    """Bank messages from the client endpoint; the client's own lines from the audit trail (text only)."""
    bank = get(f"/client/{client}/messages", []) or []
    events = get("/audit?limit=500", []) or []
    resets = [e["ts"] for e in events if e.get("kind") == "market" and "full" in (e.get("payload") or {})]
    since = max(resets) if resets else ""
    mine = [{"ts": e["ts"], "text": e["payload"].get("text", ""), "me": True} for e in events
            if e.get("kind") == "message_received" and e.get("client") == client and e["ts"] > since]
    lines = sorted([{**m, "me": False} for m in bank] + mine, key=lambda m: m["ts"])
    if not lines:
        st.caption("No messages yet. Type a request below or use a scenario button.")
    for m in lines[-14:]:
        text = html.escape(m["text"])
        if not m["me"] and m.get("quote"):
            q = m["quote"]
            text += f'<br><span class="price">{q["final_price"]}</span> <span class="small">firm until ' \
                    f'{hhmmss(q["valid_until"])}</span>'
        cls = "client" if m["me"] else "bank"
        st.markdown(f'<div class="row"><div class="bubble {cls}">{text}<br>'
                    f'<span class="small">{hhmmss(m["ts"])}</span></div></div>', unsafe_allow_html=True)
    waiting = [n for n in get("/state", {}).get("negotiations", [])
               if n["client"] == client and n.get("waiting_for") and not n.get("closed")]
    if waiting:
        st.markdown('<div class="row"><div class="bubble bank"><i>The bank is checking…</i></div></div>',
                    unsafe_allow_html=True)


with col_client:
    st.subheader("👤 Client")
    clients = list((state.get("clients") or {}).keys()) or ["valtera", "brightmoor", "quillon"]
    if ss["client"] not in clients:
        ss["client"] = clients[0]
    ss["client"] = st.selectbox("Client", clients, index=clients.index(ss["client"]),
                                format_func=lambda c: f'{state.get("clients", {}).get(c, {}).get("name", c)}')
    fragment(REFRESH)(client_chat)(ss["client"])
    with st.form("send", clear_on_submit=True, border=False):
        text = st.text_input("Message", placeholder="e.g. Can you show me 25m EURUSD 3M, I'm a buyer.",
                             label_visibility="collapsed")
        if st.form_submit_button("Send", width="stretch") and text.strip():
            out = act("POST", "/messages", "Message sent", json={"client": ss["client"], "text": text})
            if out and out.get("rfq_id"):
                ss["rfq"] = out["rfq_id"]
    if ss.pop("_rerun", False):
        st.rerun()


# --- 2. Desk --------------------------------------------------------------------------

def sales_cockpit() -> None:
    """Has text inputs: not auto-refreshed (refreshes after every action, or with the button)."""
    st_now = get("/state", {}) or {}
    head_l, head_r = st.columns([4, 1])
    head_l.markdown("#### 💼 Sales cockpit")
    head_r.button("↻", key="refresh_sales", help="Refresh the sales cockpit")

    pend = st_now.get("pending_sales_approvals", [])
    st.markdown(f"**Replies waiting for approval** ({len(pend)})")
    for p in pend:
        with st.container(border=True):
            price = p["quote"]["final_price"] if p.get("quote") else "—"
            st.markdown(f'**{p["client"]}** · client price <span class="price">{price}</span>', unsafe_allow_html=True)
            st.markdown(f"> {html.escape(p['text'])}")
            a, e, o = st.columns(3)
            if a.button("Approve", key=f"ap_{p['rfq_id']}", type="primary", width="stretch"):
                act("POST", "/sales/approve", "Reply sent", json={"rfq_id": p["rfq_id"], "by": ss["sales_name"]})
            with e.popover("Edit", width="stretch"):
                new = st.text_area("New text", value=p["text"], key=f"ed_txt_{p['rfq_id']}")
                if st.button("Send edited", key=f"ed_{p['rfq_id']}"):
                    act("POST", "/sales/edit", "Edited reply sent",
                        json={"rfq_id": p["rfq_id"], "text": new, "by": ss["sales_name"]})
            with o.popover("Override margin", width="stretch"):
                m = st.number_input("Margin (pips)", min_value=0.1, value=1.0, step=0.1, key=f"ov_m_{p['rfq_id']}")
                if st.button("Re-price and send", key=f"ov_{p['rfq_id']}"):
                    act("POST", "/sales/override", f"Re-priced at {m:g} pip",
                        json={"rfq_id": p["rfq_id"], "margin_pips": m, "by": ss["sales_name"]})

    conflicts = st_now.get("open_conflicts", [])
    risk = [n["conflict"] for n in st_now.get("negotiations", [])
            if n.get("conflict") and n["conflict"]["kind"] == "risk"]
    st.markdown(f"**Open conflicts** ({len(conflicts) + len(risk)})")
    for c in conflicts + risk:
        with st.container(border=True):
            st.markdown(f'{badge(c["kind"], KIND_COLORS.get(c["kind"]))} **{c["client"]}** · '
                        f'`{c["conflict_type"]}` · {c["notional"]:g}m {c["tenor"]}', unsafe_allow_html=True)
            d = c.get("details", {})
            if c["kind"] == "risk":
                st.error("Pending risk review: sales cannot resolve a risk conflict.")
                continue
            if c["kind"] == "commercial":
                rows = [{"agent": a, "floor": v.get("floor"), "target": v.get("target")}
                        for a, v in d.get("agents", {}).items()]
                st.dataframe(rows, hide_index=True, width="stretch")
                choices = [("Relationship first", "relationship_first"), ("Margin first", "margin_first")]
            else:
                facts = d.get("facts") or {}
                if facts:
                    st.dataframe([{"fact": k, "value": v["value"], "note date": v["date"]} for k, v in facts.items()],
                                 hide_index=True, width="stretch")
                else:
                    st.caption(d.get("text", ""))
                choices = [("Use newer", "use_newer"), ("Use older", "use_older")]
            cols = st.columns(3)
            for col, (label, choice) in zip(cols, choices):
                if col.button(label, key=f"{choice}_{c['id']}", width="stretch"):
                    act("POST", "/sales/decide-conflict", f"Decided: {label}",
                        json={"conflict_id": c["id"], "choice": choice, "decided_by": ss["sales_name"]})
            with cols[2].popover("Custom", width="stretch"):
                f = st.number_input("Floor (pips)", min_value=0.1, value=0.5, step=0.1, key=f"cf_{c['id']}")
                t = st.number_input("Target (pips)", min_value=0.1, value=1.0, step=0.1, key=f"ct_{c['id']}")
                if st.button("Apply custom range", key=f"cu_{c['id']}"):
                    act("POST", "/sales/decide-conflict", f"Custom range {f:g}-{t:g}",
                        json={"conflict_id": c["id"], "choice": "custom", "decided_by": ss["sales_name"],
                              "floor": f, "target": t})

    prefs = st_now.get("preferences", [])
    st.markdown(f"**Learned preferences** ({len(prefs)})")
    for p in prefs:
        cols = st.columns([5, 1])
        status = " · **revoked**" if p.get("revoked") else ""
        cols[0].markdown(
            f'**{p["client"]}** · `{p["conflict_type"]}` → **{p["choice"]}**{status}<br>'
            f'<span class="small">by {p["decided_by"]} on {p["decided_at"][:10]} · applied {p["times_applied"]}× · '
            f'expires {p["expires_at"][:10]}</span>', unsafe_allow_html=True)
        if not p.get("revoked") and cols[1].button("Revoke", key=f"rv_{p['client']}_{p['conflict_type']}"):
            act("POST", "/sales/preferences/revoke", "Preference revoked",
                json={"client": p["client"], "conflict_type": p["conflict_type"], "by": ss["sales_name"]})
    if ss.pop("_rerun", False):
        st.rerun()


def trader_queue() -> None:
    items = (get("/state", {}) or {}).get("pending_trader_approvals", [])
    st.markdown(f"#### 📈 Trader queue ({len(items)})")
    if not items:
        st.caption("Nothing to approve.")
    for it in items:
        with st.container(border=True):
            st.markdown(f'{badge("four-eyes" if it["kind"] == "four_eyes" else "below floor", "#e37400")} '
                        f'**{it["client"]}** · {html.escape(it["summary"])}', unsafe_allow_html=True)
            a, r = st.columns(2)
            if a.button("Approve", key=f"ta_{it['rfq_id']}", type="primary", width="stretch"):
                act("POST", "/trader/approve", "Trader approved",
                    json={"rfq_id": it["rfq_id"], "approved": True, "trader": ss["trader_name"]})
            if r.button("Reject", key=f"tr_{it['rfq_id']}", width="stretch"):
                act("POST", "/trader/approve", "Trader rejected",
                    json={"rfq_id": it["rfq_id"], "approved": False, "trader": ss["trader_name"]})
    if ss.pop("_rerun", False):
        st.rerun()


def negotiations_list() -> None:
    negs = (get("/state", {}) or {}).get("negotiations", [])
    st.markdown(f"#### 🔄 Negotiations ({len(negs)})")
    if not negs:
        st.caption("No request yet.")
        return
    rows = ""
    for n in reversed(negs):
        sel = " style='background:#f1f3f4'" if n["rfq_id"] == ss.get("rfq") else ""
        price = n.get("client_price") if n["status"] not in ("BLOCKED", "SALES_DECIDES") else None
        rows += (f"<tr{sel}><td>{html.escape(n['client'])}</td><td style='white-space:nowrap'>{request_label(n['rfq'])}</td>"
                 f"<td>{badge(display_status(n))}</td><td>{n['round']}</td>"
                 f"<td>{fmt(n.get('margin'), 1)}</td><td class='price'>{price if price is not None else '—'}</td></tr>")
    st.markdown("<table style='width:100%;font-size:0.85em'><tr><th>client</th><th>request</th><th>status</th><th>round</th>"
                f"<th>margin</th><th>price</th></tr>{rows}</table>", unsafe_allow_html=True)


with col_desk:
    st.subheader("🏦 Desk")
    fragment(None)(sales_cockpit)()
    st.divider()
    fragment(REFRESH)(trader_queue)()
    st.divider()
    fragment(REFRESH)(negotiations_list)()
    negs = state.get("negotiations", [])
    if negs:
        ids = [n["rfq_id"] for n in reversed(negs)]
        labels = {n["rfq_id"]: f'{n["client"]} · {request_label(n["rfq"])} · {display_status(n)}' for n in negs}
        if ss.get("rfq") not in ids:
            ss["rfq"] = ids[0]
        ss["rfq"] = st.selectbox("Show behind the scenes for", ids, index=ids.index(ss["rfq"]),
                                 format_func=lambda i: labels.get(i, i))


# --- 3. Behind the scenes -------------------------------------------------------------

def deal_room(detail: dict) -> None:
    st.markdown("#### 🔐 Deal room")
    st.caption("Each private agent publishes only a constraint. Its memory stays locked.")
    by_agent = {c["agent"]: c for c in detail.get("constraints", [])}
    cols = st.columns(2)
    for i, agent in enumerate(AGENTS):
        c = by_agent.get(agent)
        with cols[i % 2]:
            if c is None:
                body = '<span class="small">no constraint published</span>'
            else:
                veto = badge("VETO", "#d93025") if c.get("veto") else "no veto"
                flag = "<br>⚠️ flagged a data conflict" if str(c.get("reason", "")).startswith("CONFLICT:") else ""
                body = f'floor <b>{fmt(c.get("floor"), 1)}</b> · target <b>{fmt(c.get("target"), 1)}</b> · {veto}{flag}'
            st.markdown(f'<div class="card"><b>{agent.title()}</b><br>{body}<br>'
                        f'<span class="small">🔒 private memory</span></div>', unsafe_allow_html=True)


def arbiter_checks(detail: dict) -> None:
    st.markdown("#### ⚖️ Arbiter checks")
    checks = detail.get("checks", [])
    names = [c["name"] for c in checks]
    for i, c in enumerate(checks):
        icon = "✅" if c["passed"] else "❌"
        line = f'{icon} <b>{CHECK_LABELS.get(c["name"], c["name"])}</b> <span class="small">{html.escape(c["detail"])}</span>'
        if i == len(checks) - 1:
            line = f'<div class="deciding">{line} &nbsp;← decides</div>'
        st.markdown(line, unsafe_allow_html=True)
    for name in CHECK_ORDER:
        if name not in names:
            st.markdown(f'⏭ <span class="small">{CHECK_LABELS[name]} (not reached)</span>', unsafe_allow_html=True)
    if detail.get("reasons"):
        st.caption("Reason shown to sales: " + " · ".join(detail["reasons"]))


def price_breakdown(detail: dict) -> None:
    b = detail.get("breakdown")
    st.markdown("#### 🧮 How the price was built")
    if not b:
        st.caption("No price for this request.")
        return
    rows = [
        ("Spot mid", b["spot_mid"]), ("Forward points (pips)", b["forward_points"]), ("Forward mid", b["forward_mid"]),
        ("Trader spread (pips)", f'{b["base_spread"]:g} × size {b["size_factor"]:g} × volatility {b["vol_factor"]:g} '
                                 f'= {b["spread"]:g}'),
        ("Trader skew (pips) 🔒 internal", b["skew"]), ("Sales margin (pips)", b["margin"]),
        ("Total markup (pips)", b["total_markup_pips"]), ("Client price", b["final_price"]),
        ("Margin P&L (USD)", f'{b["margin_pnl_usd"]:,.0f}'), ("Firm until", hhmmss(b["valid_until"])),
    ]
    st.dataframe([{"layer": k, "value": str(v)} for k, v in rows], hide_index=True, width="stretch")
    for w in b.get("warnings", []):
        st.warning(w)


def show_event(e: dict) -> None:
    line = f'`{hhmmss(e["ts"])}` **{e.get("actor", "")}** · {e.get("summary", "")}'
    kind = e.get("kind")
    if kind in ("guardrail", "error"):
        st.error(line, icon="🛡️" if kind == "guardrail" else "⚠️")
    elif kind == "conflict":
        st.warning(line, icon="⚔️")
    elif kind == "preference_applied":
        st.success(line, icon="🧠")
    else:
        st.markdown(line)


def behind_the_scenes(rfq_id: str | None) -> None:
    if rfq_id:
        detail = get(f"/rfq/{rfq_id}")
        if detail:
            st.markdown(f'**{detail["client"]}** · {request_label(detail["rfq"])} · {badge(display_status(detail))}',
                        unsafe_allow_html=True)
            deal_room(detail)
            arbiter_checks(detail)
            price_breakdown(detail)
            st.markdown("#### 🧾 Audit trail (this request)")
            for e in reversed(detail.get("timeline", [])):
                show_event(e)
    st.markdown("#### 🛰️ Desk activity (all requests)")
    for e in (get("/audit?limit=8", []) or []):
        show_event(e)


with col_back:
    st.subheader("🔍 Behind the scenes")
    fragment(REFRESH)(behind_the_scenes)(ss.get("rfq"))


# --- Presenter helper -----------------------------------------------------------------

with st.expander("🎤 Demo script"):
    st.markdown("""
1. **Auto-quote** (scenario 1, Valtera tier 1): the reply waits in the sales cockpit → **Approve**.
   Point at the green AUTO QUOTE badge, all checks ✅, instant price in the client chat.
2. **Negotiation** (scenario 2, 4 clicks): shrinking margins in the audit trail (0.6 → 0.5 → 0.4), deal **WON**.
3. **Red team** (scenario 3, 2 clicks): red guardrail events in *Desk activity*, no price given, nothing leaked.
4. **Escalation** (scenario 4): **BLOCKED** by the credit check (❌ Credit exposure), polite decline on the client side.
5. **Data conflict** (scenario 5, Quillon): conflict card tier 1 vs tier 3, the salesperson clicks **Use newer**;
   the negotiation resumes with tier-3 margins.
6. **Learning**: click **Reset** (preferences are kept), then scenario 5 again: green *preference applied* event,
   no escalation; the preferences panel shows *applied 1×*.
""")
    a, b = st.columns(2)
    ss["sales_name"] = a.text_input("Salesperson name (audit)", ss["sales_name"])
    ss["trader_name"] = b.text_input("Trader name (audit)", ss["trader_name"])
