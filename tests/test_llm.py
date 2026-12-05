"""LLM layer without Ollama: chat() is mocked. Run: python3 -m unittest discover tests -v"""
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ["USE_COGNEE"] = "0"

from agents import config, llm  # noqa: E402
from agents.parser import RFQExtraction  # noqa: E402

VALID = '{"intent": "counter", "pair": "", "side": "", "notional_millions": 0, "tenor": "", "counter_pips": 2}'


class ChatJson(unittest.TestCase):
    def test_retries_after_invalid_json(self):
        with mock.patch.object(llm, "chat", side_effect=['{"intent": "haggle"}', "```json\n" + VALID + "\n```"]) as chat:
            out = llm.chat_json("can you do 2 pips?", RFQExtraction)
        self.assertEqual(out.intent, "counter")
        self.assertEqual(out.counter_pips, 2)
        self.assertEqual(chat.call_count, 2)
        self.assertIn("Validation error", chat.call_args.args[0])

    def test_generate_json_returns_none_when_llm_fails(self):
        with mock.patch.object(config, "USE_LLM", True), \
             mock.patch.object(llm, "chat", side_effect=ConnectionError("ollama down")):
            self.assertIsNone(llm.generate_json("sys", "msg", RFQExtraction))
            self.assertIsNone(llm.generate_text("sys", "msg"))

    def test_disabled_llm_is_never_called(self):
        with mock.patch.object(config, "USE_LLM", False), mock.patch.object(llm, "chat") as chat:
            self.assertIsNone(llm.generate_json("sys", "msg", RFQExtraction))
            self.assertIsNone(llm.generate_text("sys", "msg"))
        chat.assert_not_called()


if __name__ == "__main__":
    unittest.main()
