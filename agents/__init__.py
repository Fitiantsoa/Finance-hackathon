"""Person A's public API. Person B imports only from here:

    from agents import parse_rfq, get_constraints, write_reply, record_outcome, record_sales_decision
"""
from .parser import parse_rfq
from .private_agents import get_constraints
from .negotiator import write_reply
from .learning import record_outcome, record_sales_decision
from .memory import reset_state, read_deal_room

__all__ = ["parse_rfq", "get_constraints", "write_reply", "record_outcome", "record_sales_decision",
           "reset_state", "read_deal_room"]
