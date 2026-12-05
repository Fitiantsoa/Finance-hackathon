"""Client screen: the client talks to its own agent, which negotiates with the bank's agent.
Messages and prices only, never internal data."""
from __future__ import annotations

import streamlit as st

from common import act, chat_lines, client_names, fragment, get, hhmmss, rerun_if_needed

ss = st.session_state
names = client_names(get("/state", {}) or {})
if ss["client"] not in names:
    ss["client"] = next(iter(names))

head, pick = st.columns([3, 2], vertical_alignment="bottom")
head.title("👤 Client portal")
ss["client"] = pick.selectbox("You are", list(names), index=list(names).index(ss["client"]),
                              format_func=names.get)
client = ss["client"]

WHO = {"client": ("user", "🧑‍💼", None), "client_agent": ("assistant", "🤖", "Your agent"),
       "bank_agent": ("assistant", "🏦", "Bank's agent"), None: ("assistant", "🏛️", "Bank")}


def send(text: str) -> None:
    out = act("POST", "/messages", "Sent", json={"client": client, "text": text})
    if out and out.get("rfq_id"):
        ss["rfq"] = out["rfq_id"]


def decide_buttons(action: dict, pair: str | None) -> None:
    """No agreement inside the client's limits: accept the bank's best, give a new limit, or cancel."""
    best = action["bank_best"]
    a, c = st.columns(2)
    if a.button(f"✅ Accept {best}", key="decide_accept", type="primary", width="stretch"):
        send(f"OK, I accept {best}.")
    if c.button("✖ Cancel", key="decide_cancel", width="stretch"):
        send("No, cancel.")
    n, b = st.columns([2, 1], vertical_alignment="bottom")
    dec = 3 if (pair or "").endswith("JPY") else 5
    new = n.number_input("New limit", value=float(best), step=10 ** -(dec - 1), format=f"%.{dec}f",
                         key="decide_limit")
    if b.button("Send", key="decide_send", width="stretch"):
        send(f"My new limit is {new:.{dec}f}.")


@fragment("1s")
def conversation() -> None:
    lines = chat_lines(client)
    shown = lines[-40:]
    box = st.container(height=600, border=True)
    with box:
        if not lines:
            st.caption("Tell your agent what you want, e.g. “buy 25m EURUSD 3M between 1.0870 and 1.0880”, "
                       "or use the form on the right.")
        for i, m in enumerate(shown):
            role, avatar, label = WHO.get(m.get("speaker"), WHO[None])
            with st.chat_message(role, avatar=avatar):
                tag = f":gray[**{label}** · {hhmmss(m['ts'])}]" if label else f":gray[{hhmmss(m['ts'])}]"
                st.markdown(f"{tag}  \n{m['text']}")
                if i == len(shown) - 1 and (m.get("action") or {}).get("type") == "decide":
                    decide_buttons(m["action"], (m.get("quote") or {}).get("pair") or ss.get("_pair"))
        last = lines[-1] if lines else None
        if last and last.get("speaker") in ("client", "client_agent", "bank_agent") and not last.get("action"):
            with st.chat_message("assistant", avatar="⏳"):
                st.markdown("_Agents are negotiating…_")
    ss["_client_lines"] = lines
    rerun_if_needed()


@fragment("2s")
def deal_card() -> None:
    lines = ss.get("_client_lines") or chat_lines(client)
    deal = next((m for m in reversed(lines) if m.get("quote")), None)
    offer = next((m for m in reversed(lines) if m.get("speaker") == "bank_agent"), None)
    with st.container(border=True):
        st.markdown("#### Your trade")
        if deal is not None and (offer is None or deal["ts"] >= offer["ts"]):
            q = deal["quote"]
            side = "You buy" if q["side"] == "buy" else "You sell"
            st.markdown(f"{side} **{q['notional']:g}m {q['pair']}** · {q['tenor']}")
            st.markdown(f'<div class="price-big">{q["final_price"]}</div>', unsafe_allow_html=True)
            st.success("Deal done. Confirmation to follow.", icon="✅")
        elif offer is not None:
            st.caption("Bank's latest offer")
            st.markdown(f"**{offer['text']}**")
        else:
            st.caption("No trade yet. Your agent negotiates inside your limits; you only step in if no "
                       "agreement is possible.")


chat_col, side_col = st.columns([3, 2], gap="large")

with chat_col:
    conversation()
    text = st.chat_input("Tell your agent what you want…")
    if text:
        send(text)

with side_col:
    deal_card()
    with st.container(border=True):
        st.markdown("#### New request")
        c1, c2 = st.columns(2)
        pair = c1.selectbox("Pair", ["EURUSD", "GBPUSD", "USDJPY"], key="req_pair")
        side = c2.segmented_control("I want to", ["buy", "sell"], default="buy", key="req_side") or "buy"
        c3, c4 = st.columns(2)
        amount = c3.number_input("Amount (millions)", min_value=1, max_value=500, value=25, step=1)
        tenor = c4.selectbox("Tenor", ["SPOT", "1W", "1M", "3M", "1Y"], index=3, key="req_tenor")
        ss["_pair"] = pair
        mid = (get(f"/market/{pair}/{tenor}", {}) or {}).get("mid")
        dec, pip = (3, 0.01) if pair.endswith("JPY") else (5, 0.0001)
        if mid:
            st.caption(f"Market indication: **{mid:.{dec}f}**")
            lo_default, hi_default = mid - 3 * pip, mid + 6 * pip
            if side == "sell":
                lo_default, hi_default = mid - 6 * pip, mid + 3 * pip
            c5, c6 = st.columns(2)
            key = f"{pair}_{tenor}_{side}"
            low = c5.number_input("Min price", value=round(lo_default, dec), step=pip, format=f"%.{dec}f",
                                  key=f"lo_{key}")
            high = c6.number_input("Max price", value=round(hi_default, dec), step=pip, format=f"%.{dec}f",
                                   key=f"hi_{key}")
            st.caption("Buying: you start at the min and never pay more than the max. "
                       "Selling: you start at the max and never accept less than the min. "
                       "The bank never sees your limit.")
            if st.button("Send to my agent", type="primary", width="stretch", disabled=low > high):
                send(f"I want to {side} {amount}m {pair} {tenor} between {low:.{dec}f} and {high:.{dec}f}.")
        else:
            st.caption("No market data for this pair and tenor.")

rerun_if_needed()
