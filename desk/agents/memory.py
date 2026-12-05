"""Cognee Cloud memory. Owner: Person A.

NOTE: exact Cognee parameter names change between versions. Check them against the
installed version's docs (e.g. `help(cognee.remember)`) before relying on them.
Checked against cognee 1.6.x: remember(data, dataset_name, session_id=...),
recall(query_text, datasets=...), improve(dataset, session_ids=...).
"""
from __future__ import annotations

from typing import Any

import cognee

TRADER_PRIVATE = "trader_private"
RELATIONSHIP_PRIVATE = "relationship_private"
RISK_PRIVATE = "risk_private"
DEAL_ROOM = "deal_room"
DATASETS = [TRADER_PRIVATE, RELATIONSHIP_PRIVATE, RISK_PRIVATE, DEAL_ROOM]


async def connect() -> Any:
    """Reads COGNEE_SERVICE_URL and COGNEE_API_KEY from the environment."""
    return await cognee.serve()


async def remember(text: str, dataset: str, session_id: str | None = None) -> Any:
    return await cognee.remember(text, dataset_name=dataset, session_id=session_id)


async def recall(query: str, datasets: list[str]) -> list[Any]:
    return await cognee.recall(query_text=query, datasets=datasets)


async def improve(dataset: str, session_ids: list[str] | None = None) -> Any:
    return await cognee.improve(dataset=dataset, session_ids=session_ids)
