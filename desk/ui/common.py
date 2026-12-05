"""Shared helpers for the three screens. The UI only talks to the API (API_URL); no engine imports."""
from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Any

import requests
import streamlit as st

API_URL = os.getenv("API_URL", "http://localhost:8000").rstrip("/")

STATUS = {   # label shown everywhere, badge colour
    "AUTO_QUOTE": ("Auto-quoted", "green"), "NEGOTIATING": ("Negotiating", "blue"),
    "SALES_REVIEW": ("Sales to review", "orange"), "SALES_DECIDES": ("Sales to decide", "orange"),
    "TRADER_APPROVAL": ("Trader to approve", "orange"), "BLOCKED": ("Blocked", "red"),
    "WON": ("Won", "green"), "LOST": ("Lost", "gray"), "NO_AGREEMENT": ("No agreement", "orange"),
}
STATUS_ICON = {"green": "🟢", "blue": "🔵", "orange": "🟠", "red": "🔴", "gray": "⚪"}

CHECK_LABELS = {
    "kyc": "Client is onboarded (KYC)", "restricted_currency": "Currency is allowed",
    "agent_veto": "No agent veto", "credit": "Within the credit limit", "data_conflict": "Client data is consistent",
    "sales_preference": "Learned sales preference", "agent_disagreement": "Agents agree on a price range",
    "sales_decision": "Sales decision", "four_eyes": "No trader approval needed",
    "auto_quote": "Small and simple enough to auto-quote", "negotiate": "Negotiate inside the range",
}
CHECK_ORDER = ["kyc", "restricted_currency", "agent_veto", "credit", "data_conflict", "agent_disagreement",
               "four_eyes", "auto_quote", "negotiate"]

CSS = """
<style>
html, body, [class*="css"] { font-size: 17px; }
[data-testid="stAppDeployButton"], [data-testid="stMainMenu"], [data-testid="stDecoration"] { display: none; }
.block-container { padding-top: 3.2rem !important; padding-bottom: 1rem !important; max-width: 1600px; }
h1 { font-size: 1.9rem !important; }
h3 { font-size: 1.3rem !important; }
.price-big { font-size: 2.6rem; font-weight: 800; letter-spacing: 0.01em; line-height: 1.1; }
.muted { color: #5f6368; font-size: 0.85em; }
.deciding { background: #fff4e5; border-left: 4px solid #e37400; padding: 4px 10px; border-radius: 4px; }
</style>
"""


# --- API ------------------------------------------------------------------------------

def api(method: str, path: str, **kw) -> tuple[bool, Any]:
    """(ok, json or error message). Never raises."""
    try:
        r = requests.request(method, f"{API_URL}{path}", timeout=60, **kw)
    except requests.RequestException:
        return False, "The API is not reachable"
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
    """Run a button action, toast the result and rerun the whole page."""
    ok, data = api(method, path, **kw)
    st.toast(ok_msg if ok else str(data), icon="✅" if ok else "⚠️")
    st.session_state["_rerun"] = True
    return data if ok else None


def rerun_if_needed() -> None:
    if st.session_state.pop("_rerun", False):
        st.rerun()


def fragment(run_every: str | None = None):
    """st.fragment when available (auto-refresh), else a plain function."""
    return st.fragment(run_every=run_every) if hasattr(st, "fragment") else (lambda f: f)


# --- Formatting -----------------------------------------------------------------------

def parse_ts(ts: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(ts) if ts else None
    except ValueError:
        return None


def hhmmss(ts: str | None) -> str:
    dt = parse_ts(ts)
    return dt.astimezone().strftime("%H:%M:%S") if dt else ""


def seconds_left(ts: str | None) -> int:
    dt = parse_ts(ts)
    return max(0, int((dt - datetime.now(timezone.utc)).total_seconds())) if dt else 0


def request_label(rfq: dict) -> str:
    return f'{rfq["notional"]:g}m {rfq["pair"]} {rfq["tenor"]} {"buy" if rfq["side"] == "buy" else "sell"}'


def status_key(n: dict, pending_sales: set[str] | None = None) -> str:
    """One status per request, from the API summary."""
    if pending_sales and n["rfq_id"] in pending_sales and not n.get("closed"):
        return "SALES_REVIEW"
    if n["status"] != "OFFERED":
        return n["status"]
    last = n["checks"][-1]["name"] if n.get("checks") else ""
    return "AUTO_QUOTE" if last == "auto_quote" and n.get("round", 0) == 0 else "NEGOTIATING"


def badge(key: str) -> str:
    label, color = STATUS.get(key, (key.replace("_", " ").title(), "gray"))
    return f":{color}-badge[{label}]"


def status_text(key: str) -> str:
    label, color = STATUS.get(key, (key.replace("_", " ").title(), "gray"))
    return f"{STATUS_ICON[color]} {label}"


def client_names(state: dict) -> dict[str, str]:
    clients = state.get("clients") or {}
    return {c: v.get("name", c) for c, v in clients.items()} or {
        "valtera": "Valtera Capital", "brightmoor": "Brightmoor Logistics", "quillon": "Quillon Industries"}


def chat_lines(client: str) -> list[dict]:
    """The client's chat: its own lines, its agent's, the bank agent's and the desk's, in time order."""
    msgs = get(f"/client/{client}/messages", []) or []
    return [{**m, "me": m.get("speaker") == "client"} for m in msgs]
