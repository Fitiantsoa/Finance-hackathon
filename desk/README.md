# Agentic Sales-Trader Desk

Multi-agent desk for FX price requests (RFQs). Private agents (trader, relationship, risk)
keep their own memory and publish only constraints; a deterministic arbiter computes a price
range; a negotiator talks to the client inside it; sales and trader approve or take over.

## Prerequisites
- Python 3.11+
- [Ollama](https://ollama.com) running locally, with the model from `GEMMA_MODEL` pulled:
  `ollama pull gemma4:26b` (use the exact name you put in `.env`)
- A Cognee Cloud API key and a MongoDB Atlas connection string

## Install
```bash
cd desk
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env      # then fill in the values
```

## Check the setup
```bash
python scripts/check_setup.py     # PASS/FAIL for env, Ollama, chat_json, Cognee, MongoDB, contracts
```

## Run
```bash
uvicorn api.main:app --reload     # API on http://localhost:8000
streamlit run ui/app.py           # UI (in a second terminal, from desk/)
```
`USE_FAKE_AGENTS=true` makes the engine use `agents/fake_interface.py`, so Person B can build
without the real agents. Always import agents with `from agents import ...`.

## Who owns what
| Folder | Owner |
|---|---|
| `agents/` | Person A |
| `engine/`, `api/`, `ui/` | Person B |
| `shared/`, `data/` | Both: change only when both agree |
| `scripts/` | Both |
