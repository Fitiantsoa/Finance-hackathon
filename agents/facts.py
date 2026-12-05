"""Conflict resolution in the data: dated facts.

For each (client, key):
  - the newest date wins -> "current"
  - older facts -> "superseded" (ignored, but kept for the audit log)
  - two DIFFERENT values on the newest date -> "conflicting" (flag it, a human decides)
"""
from __future__ import annotations

from collections import defaultdict


def resolve_facts(facts: list[dict], client: str) -> dict:
    by_key: dict[str, list[dict]] = defaultdict(list)
    for f in facts:
        if f.get("client") == client:
            by_key[f["key"]].append(f)

    current: dict = {}
    superseded: list[dict] = []
    conflicting: list[dict] = []

    for key, items in by_key.items():
        items = sorted(items, key=lambda f: f["date"])
        newest_date = items[-1]["date"]
        newest = [f for f in items if f["date"] == newest_date]
        superseded.extend(f for f in items if f["date"] != newest_date)

        values = {repr(f["value"]) for f in newest}
        if len(values) > 1:
            conflicting.append({"key": key, "date": newest_date, "values": [f["value"] for f in newest],
                                "sources": [f.get("source", "") for f in newest]})
        else:
            current[key] = newest[0]["value"]

    return {"current": current, "superseded": superseded, "conflicting": conflicting}
