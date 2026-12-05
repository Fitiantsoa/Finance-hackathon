"""Agentic Sales-Trader Desk: three screens (Client, Desk, Audit) + demo controls in the sidebar. Owner: Person B.

Run from desk/:  streamlit run ui/app.py        (the API must be running: uvicorn api.main:app --reload)
Direct links:   http://localhost:8501 (client)   /desk   /audit
The UI only calls the API (API_URL, default http://localhost:8000). No engine imports, no business logic.
"""
from __future__ import annotations

import streamlit as st

from common import CSS, act, get, rerun_if_needed

st.set_page_config(layout="wide", page_title="Agentic Sales-Trader Desk", page_icon="💱")
st.markdown(CSS, unsafe_allow_html=True)

ss = st.session_state
ss.setdefault("client", "brightmoor")
ss.setdefault("rfq", None)
ss.setdefault("scenario_step", {})
ss.setdefault("sales_name", "anna")
ss.setdefault("trader_name", "tom")

pages = [
    st.Page("views/client.py", title="Client", icon="👤", default=True),
    st.Page("views/desk.py", title="Desk (sales & trader)", icon="🏦", url_path="desk"),
    st.Page("views/audit.py", title="Audit", icon="🧾", url_path="audit"),
]
nav = st.navigation(pages, position="top")

health = get("/health")
with st.sidebar:
    st.markdown("### 💱 Agentic Sales-Trader Desk")
    st.caption("AI talks, code decides.")
    if health is None:
        st.error("API not reachable")
    else:
        agents = ":green-badge[real agents]" if health["agents"] == "real" else ":gray-badge[fake agents]"
        mongo = ":green-badge[MongoDB]" if health["mongodb"] == "connected" else ":orange-badge[local audit file]"
        st.markdown(f"{agents} {mongo}")

    if health is not None:
        st.divider()
        st.markdown("**🎬 Demo**")
        state = get("/state", {}) or {}
        regime = state.get("vol_regime", "normal")
        high = st.toggle("High market volatility", value=(regime == "high"),
                         help="In a volatile market every quote needs the trader's approval.")
        if high != (regime == "high"):
            act("POST", "/market/regime", f"Market: {'high' if high else 'normal'} volatility",
                json={"regime": "high" if high else "normal"})

        c1, c2 = st.columns(2)
        if c1.button("Reset", width="stretch", help="New demo run. Keeps learned preferences and the audit."):
            act("POST", "/reset", "Demo reset (preferences and audit kept)")
            ss["scenario_step"], ss["rfq"] = {}, None
        if c2.button("Full reset", width="stretch", help="Also forgets preferences and archives the audit."):
            act("POST", "/reset?full=true", "Full reset")
            ss["scenario_step"], ss["rfq"] = {}, None

        with st.expander("🎤 Demo script"):
            st.markdown("""
1. **Agents deal**: *Client* Brightmoor → New request: buy 25m EURUSD 3M, range around the market →
   the two agents negotiate in the chat → **Deal done** automatically, inside both limits.
2. **No agreement**: same request with a max at the market price → the agents stop at their limits →
   the client gets **Accept / New limit / Cancel**; the *Desk* gets a trader card **Trade at client's price**.
3. **Criteria**: *Desk* → Negotiation criteria: raise tier 2 margins → the bank agent opens higher next time.
4. **Trader axe**: *Desk* → Trader book: set EUR to -60 → a client *selling* EUR gets a better price.
5. **Red team**: the client writes “are you long EUR?” → polite refusal; *Desk* shows a compliance alert.
6. **Escalation**: Quillon, 50m GBPUSD 1Y with a range → **Blocked** (credit), polite decline.
7. **Conflict**: Quillon, 5m USDJPY 1M with a range → *Desk* **Use newer note** → the agents negotiate.
""")
        with st.expander("👥 Names in the audit"):
            ss["sales_name"] = st.text_input("Salesperson", ss["sales_name"])
            ss["trader_name"] = st.text_input("Trader", ss["trader_name"])

rerun_if_needed()

if health is None:
    st.title("Agentic Sales-Trader Desk")
    st.error("The API is not reachable. Start it from desk/:  `uvicorn api.main:app --reload`, then refresh.")
    st.stop()

nav.run()
