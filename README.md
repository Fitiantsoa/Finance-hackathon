# Agentic Sales-Trader Desk

AI agents that handle FX client price requests (RFQs) for a bank desk. **AI talks, code decides.**
Private agents keep their own memory and only publish constraints; the negotiator that talks to the client never sees confidential data.

## Quick start

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # add keys; everything also runs WITHOUT keys (fallback mode)

python3 demo_person_a.py                   # all demo scenes, Person A side
python3 -m unittest discover tests -v      # tests, no keys needed
```

## Layout

```
contracts.py          shared data contracts (RFQ, Constraint, Decision, Outcome): change only together
mock_data/            market prices, clients, demo scripts, and each agent's PRIVATE seed memory
agents/               Person A: LLM parsing (Gemma via Ollama), private agents, Cognee memory, negotiator, learning
  __init__.py         the 5 functions Person B imports
demo_person_a.py      runs Person A alone with a tiny fake engine (replace with Person B's engine)
tests/
engine/, app.py       Person B: pricing, arbiter, negotiation loop, FastAPI, Streamlit (to do)
```

## Person A -> Person B interface

```python
from agents import parse_rfq, get_constraints, write_reply, record_outcome, record_sales_decision, reset_state

rfq = parse_rfq(text, client="acme", rfq_id=None)   # -> RFQ (intent, counter_pips, flags included)
cs  = get_constraints(rfq)                          # -> list[Constraint] (risk, trader, relationship, revenue)
msg = write_reply(rfq, decision)                    # -> str, safe client message
changes = record_outcome(outcome)                   # -> list of learned changes, write them to the audit log
changes = record_sales_decision("globex", "revenue_vs_relationship", "relationship_first")
```

Person B switches on **flags**, never on `reason` text:

| Where | Flag | Suggested engine action |
|---|---|---|
| RFQ | `INFO_LEAK_ATTEMPT`, `PROMPT_INJECTION` | BLOCKED, reply with `write_reply`, log for compliance |
| Constraint | `veto=True` | BLOCKED, human handoff with summary |
| Constraint | `CONFLICTING_DATA`, `AGENT_CONFLICT` | SALES_DECIDES, then call `record_sales_decision` |
| Constraint | `HIGH_VOLATILITY` | TRADER_APPROVAL |
| Constraint | `AXE_MATCH` (trader `floor`) | below the revenue floor, trader may accept privately down to this floor |
| Risk | `max_auto_notional` | notional <= this -> AUTO_QUOTE |

Margins are in pips. `side` is always the client's side.

## Modes

- LLM: local Gemma via Ollama's OpenAI-compatible endpoint (`ollama pull gemma4:26b`, `GEMMA_MODEL`, `OLLAMA_BASE_URL`): parses messages and rephrases replies. `USE_LLM=0` or Ollama down -> regex/template fallbacks. An output guard rejects any reply that mentions confidential terms or numbers not in the decision.
- `USE_COGNEE=1` + Cognee Cloud keys: memory writes are mirrored to Cognee (one dataset per agent) and `cognee.improve()` runs after each negotiation. The numbers the code decides on stay in local state files, so the demo is reproducible.
- Call `reset_state()` at the start of every demo run.
