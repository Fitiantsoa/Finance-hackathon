"""Single import point for Person B: picks fake or real agents from USE_FAKE_AGENTS.

    from agents import parse_rfq, get_constraints, write_reply, record_outcome, record_sales_decision
"""
from shared.config import settings

if settings.use_fake_agents:
    from .fake_interface import get_constraints, parse_rfq, record_outcome, record_sales_decision, write_reply
else:
    from .interface import get_constraints, parse_rfq, record_outcome, record_sales_decision, write_reply

__all__ = ["parse_rfq", "get_constraints", "write_reply", "record_outcome", "record_sales_decision"]
