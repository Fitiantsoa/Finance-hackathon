"""Streamlit UI with placeholder sections. Owner: Person B.
Run from desk/:  streamlit run ui/app.py"""
from __future__ import annotations

import os
from typing import Any

import requests
import streamlit as st

API_URL = os.getenv("API_URL", "http://localhost:8000")

st.set_page_config(page_title="Agentic Sales-Trader Desk", layout="wide")
st.title("Agentic Sales-Trader Desk")


def fetch(path: str) -> dict[str, Any] | None:
    try:
        resp = requests.get(f"{API_URL}{path}", timeout=3)
        resp.raise_for_status()
        return resp.json()
    except requests.RequestException:
        return None


state = fetch("/state")
if state is None:
    st.warning(f"The API is not reachable at {API_URL}. Start it with `uvicorn api.main:app --reload` from desk/.")
    state = {}

chat_col, sales_col, trader_col = st.columns(3)

with chat_col:
    st.subheader("Client chat")
    # TODO(Person B): show messages and POST /messages.
    for line in state.get("chat", []):
        st.write(line)
    st.text_input("Client message", key="client_msg", disabled=True, placeholder="TODO(Person B)")

with sales_col:
    st.subheader("Sales cockpit")
    # TODO(Person B): approve / override / decide conflict buttons.
    st.json(state.get("sales_queue", []))

with trader_col:
    st.subheader("Trader queue")
    # TODO(Person B): quotes waiting for trader approval.
    st.json(state.get("trader_queue", []))

room_col, audit_col = st.columns(2)

with room_col:
    st.subheader("Deal room")
    st.caption("Published constraints only. Private agent memory stays locked.")
    for agent in ("trader", "relationship", "risk"):
        st.markdown(f"🔒 **{agent}_private**: locked")
    st.json(state.get("deal_room", []))

with audit_col:
    st.subheader("Audit log")
    audit = fetch("/audit") or {}
    st.json(audit.get("events", []))
