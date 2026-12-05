"""Audit screen: every decision by an agent or a human, who / what / when / why. Internal only."""
from __future__ import annotations

import json

import streamlit as st

from common import client_names, fragment, get, hhmmss, request_label

ss = st.session_state
KINDS = {   # event kind -> (label, icon)
    "message_received": ("Client message", "💬"), "rfq_parsed": ("Request understood", "📝"),
    "constraints": ("Agent constraints", "🔐"), "checks": ("Arbiter checks", "⚖️"), "decision": ("Decision", "🎯"),
    "offer": ("Price sent", "💱"), "client_reply": ("Client reply", "↩️"), "guardrail": ("Guardrail", "🛡️"),
    "conflict": ("Conflict", "⚔️"), "preference_applied": ("Preference applied", "🧠"),
    "sales_action": ("Sales action", "🧑‍💼"), "trader_action": ("Trader action", "📈"), "outcome": ("Outcome", "🏁"),
    "feedback": ("Client feedback", "🗣️"), "market": ("Market / demo", "🌐"), "error": ("Error", "⚠️"),
}
HUMAN = {"sales_action", "trader_action"}

state = get("/state", {}) or {}
names = client_names(state)
rfq_client = {n["rfq_id"]: n["client"] for n in state.get("negotiations", [])}
rfq_labels = {n["rfq_id"]: request_label(n["rfq"]) for n in state.get("negotiations", [])}

st.title("🧾 Audit trail")
st.caption("Append-only record of every decision: who, what, when and why. Nothing is ever edited or deleted.")

f1, f2, f3, f4 = st.columns([1.2, 1.6, 2.2, 1.2])
client_f = f1.selectbox("Client", ["All"] + list(names), format_func=lambda c: "All clients" if c == "All" else names[c])
rfq_opts = ["All"] + list(reversed(list(rfq_labels)))
rfq_default = rfq_opts.index(ss["audit_rfq"]) if ss.get("audit_rfq") in rfq_opts else 0
rfq_f = f2.selectbox("Request", rfq_opts, index=rfq_default,
                     format_func=lambda r: "All requests" if r == "All" else
                     f"{names.get(rfq_client.get(r), '')} · {rfq_labels.get(r, r)}")
ss["audit_rfq"] = rfq_f
kind_f = f3.multiselect("Event types", list(KINDS), format_func=lambda k: f"{KINDS[k][1]} {KINDS[k][0]}",
                        placeholder="All event types")
search = f4.text_input("Search", placeholder="e.g. credit, anna")
quick = st.segmented_control("Quick filter", ["Everything", "Humans only", "Guardrails & conflicts", "Outcomes"],
                             default="Everything", label_visibility="collapsed")


@fragment("3s")
def trail() -> None:
    events = get(f"/audit?limit=1000{'&rfq_id=' + rfq_f if rfq_f != 'All' else ''}", []) or []
    if client_f != "All":
        events = [e for e in events if (e.get("client") or rfq_client.get(e.get("rfq_id"))) == client_f]
    if kind_f:
        events = [e for e in events if e.get("kind") in kind_f]
    if quick == "Humans only":
        events = [e for e in events if e.get("kind") in HUMAN]
    elif quick == "Guardrails & conflicts":
        events = [e for e in events if e.get("kind") in ("guardrail", "conflict", "error")]
    elif quick == "Outcomes":
        events = [e for e in events if e.get("kind") in ("outcome", "feedback", "preference_applied")]
    if search:
        s = search.lower()
        events = [e for e in events if s in json.dumps(e, default=str).lower()]

    k1, k2, k3, k4 = st.columns(4)
    k1.metric("Events", len(events))
    k2.metric("Human decisions", sum(e.get("kind") in HUMAN for e in events))
    k3.metric("Guardrails triggered", sum(e.get("kind") == "guardrail" for e in events))
    k4.metric("Conflicts", sum(e.get("kind") == "conflict" for e in events))

    if not events:
        st.info("No event matches these filters.")
        return
    table = [{"Time": hhmmss(e["ts"]), "Event": f"{KINDS.get(e.get('kind'), (e.get('kind'), '•'))[1]} "
                                               f"{KINDS.get(e.get('kind'), (e.get('kind'), ''))[0]}",
              "Who": e.get("actor", ""), "Client": names.get(e.get("client") or "", e.get("client") or ""),
              "Request": rfq_labels.get(e.get("rfq_id"), e.get("rfq_id") or "—"), "What happened": e.get("summary", "")}
             for e in events]
    ev = st.dataframe(table, hide_index=True, width="stretch", height=480, on_select="rerun",
                      selection_mode="single-row", key=f"audit_table_{len(events)}",
                      column_config={"Time": st.column_config.TextColumn(width="small"),
                                     "What happened": st.column_config.TextColumn(width="large")})
    sel = ev.selection.rows if ev else []
    if sel:
        e = events[sel[0]]
        with st.container(border=True):
            label, icon = KINDS.get(e.get("kind"), (e.get("kind"), "•"))
            st.markdown(f"#### {icon} {label} · {hhmmss(e['ts'])} · {e.get('actor', '')}")
            st.markdown(e.get("summary", ""))
            st.json(e.get("payload") or {}, expanded=True)
    else:
        st.caption("Click a row to see the full record.")
    st.download_button("⬇️ Download these events (JSON)", json.dumps(events, indent=2, default=str),
                       file_name="audit_trail.json", mime="application/json")


trail()
