"""Single import point for Person B: picks fake or real agents from USE_FAKE_AGENTS.

    from agents import parse_rfq, get_constraints, write_reply, record_outcome, record_sales_decision
    from agents import screen_message, parse_counter, reset_state, deal_room   # extras
"""
from shared.config import settings

if settings.use_fake_agents:
    from .fake_interface import (deal_room, get_constraints, parse_counter, parse_rfq, record_outcome,
                                 record_sales_decision, reset_state, screen_message, write_reply)
else:
    from .interface import (deal_room, get_constraints, parse_counter, parse_rfq, record_outcome,
                            record_sales_decision, reset_state, screen_message, write_reply)

__all__ = ["parse_rfq", "get_constraints", "write_reply", "record_outcome", "record_sales_decision",
           "screen_message", "parse_counter", "reset_state", "deal_room"]
