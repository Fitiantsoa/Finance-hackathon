# agents/ (Person A)

Real agents behind `from agents import ...` when `USE_FAKE_AGENTS=false`. No change to `shared/contracts.py`.

```bash
cd desk
USE_FAKE_AGENTS=false python -m scripts.demo_agents   # all 6 scenarios with the real agents
python -m pytest tests/test_agents.py -q              # no Ollama / Cognee needed
```

## For Person B

| Call | Notes |
|---|---|
| `parse_rfq(text)` | raises `ValueError` if no pair or no amount (API answers NEED_DETAILS) |
| `get_constraints(rfq)` | 3 constraints: trader, relationship, risk; also written to the deal room |
| `write_reply(rfq, decision)` | client-safe text; follows the public hints in `decision.reasons` (best_price, clarify, checking, price_refreshed, feedback_request, feedback_thanks); refuses info-leak / injection itself |
| `record_outcome(outcome)` | lost -> target -0.1 next time (bounded -0.4..+0.3, never below floor) |
| `record_sales_decision(client, conflict_type, choice)` | noted in the relationship agent's memory; preferences are re-applied by `engine/conflicts.py` |
| extras: `screen_message(text)`, `parse_counter(text)`, `reset_state()`, `deal_room(rfq_id)` | `parse_counter` -> `{"intent": accept\|reject\|counter\|other, "counter_pips", "flags"}` |

Reason conventions used by `engine/arbiter.py` (tested end to end in `tests/test_agents.py`):
- `SKEW:+0.4 ...` trader axe (internal only) -> arbiter applies the skew
- `CONFLICT: tier tier1 (note 2025-03-10) vs tier3 (note 2026-11-20)` dated notes disagree -> `SALES_DECIDES` (format parsed by `engine/conflicts.FACTS_RE`)
- `VETO: ...` with `veto=True` -> `BLOCKED` (info-leak, prompt injection, restricted pair, alert, unknown client)
- credit exposure is the arbiter's check 4, not the risk agent's
- `LEARNED: ...` is informational

## Settings (.env)

| Variable | Default | Effect |
|---|---|---|
| `AGENT_LLM_PARSE` | true | Gemma fills fields the regex missed |
| `AGENT_LLM_SCREEN` | true | Gemma can ADD an info-leak / injection flag the regex missed (never remove one) |
| `AGENT_LLM_REPLY` | false | Gemma rephrases replies; an output guard falls back to the template on any leak |
| `USE_COGNEE` | true if `COGNEE_API_KEY` set | mirror memory notes to each agent's Cognee dataset in the background; `improve()` after each outcome |

If Ollama is down, the first failure switches the LLM off for the process (regex only, no lag).
Private memory: `agents/private/*.json` (seed) and `agents/state/` (runtime, gitignored).
