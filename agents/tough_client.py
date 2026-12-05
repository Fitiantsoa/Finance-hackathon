"""Scripted "tough client" for reproducible demos.

Default: plays the fixed lines from mock_data/demo_scenarios.json.
improvise=True: asks Gemini for a short tough reply instead (falls back to the script).
"""
from __future__ import annotations

import json

from . import config, llm


def load_scenarios() -> dict:
    return json.loads((config.MOCK_DIR / "demo_scenarios.json").read_text())


class ScriptedClient:
    def __init__(self, scenario: str, improvise: bool = False):
        self.scenario = load_scenarios()[scenario]
        self.client = self.scenario["client"]
        self.lines = list(self.scenario["messages"])
        self.improvise = improvise
        self.i = 0

    def next_message(self, last_bank_reply: str | None = None) -> str | None:
        if self.i >= len(self.lines):
            return None
        line = self.lines[self.i]
        self.i += 1
        if self.improvise and last_bank_reply and self.i > 1:
            alt = llm.generate_text(
                "You are a tough but professional FX client haggling with a bank. One short sentence.",
                f"The bank said: {last_bank_reply}\nYour scripted intent: {line}\nSay it your way, keep any number.")
            return alt or line
        return line

    def why_we_lost(self) -> str:
        return self.scenario.get("loss_feedback", "Another bank was tighter.")
