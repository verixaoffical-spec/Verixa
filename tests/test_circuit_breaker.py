"""Hardening 24: a model whose provider keeps failing is skipped for a while, then tried again."""
import asyncio
import types
import unittest
from unittest import mock

from agents import llm


def answer(text):
    return types.SimpleNamespace(choices=[types.SimpleNamespace(message=types.SimpleNamespace(content=text))], usage=None)


class CircuitBreakerTests(unittest.TestCase):
    def setUp(self):
        mock.patch.object(llm, "BREAK_AFTER", 3).start()
        mock.patch.dict(llm._failures, clear=True).start()
        mock.patch.object(llm, "chain", lambda task: ["groq/down", "groq/up"]).start()
        mock.patch.object(llm, "_has_key", lambda m: True).start()
        self.addCleanup(mock.patch.stopall)
        self.called = []

    def ask(self, bad_json=False):
        async def fake(model, **kw):
            self.called.append(model)
            if model == "groq/down":
                raise TimeoutError("no answer")
            return answer("not json" if bad_json else '{"ok": true}')
        with mock.patch.object(llm.litellm, "acompletion", fake):
            return asyncio.run(llm.ask("classify", "s", "u"))

    def test_skipped_after_three_failures_and_tried_again_after_the_pause(self):
        for _ in range(3):
            self.assertEqual(self.ask(), ({"ok": True}, "groq/up"))
        self.assertEqual(self.called.count("groq/down"), 3)
        self.ask()
        self.assertEqual(self.called.count("groq/down"), 3)  # open: not even tried
        with mock.patch.object(llm.time, "monotonic", return_value=llm.time.monotonic() + llm.COOL_DOWN + 1):
            self.ask()
        self.assertEqual(self.called.count("groq/down"), 4)  # one try after the pause

    def test_a_success_closes_it_and_a_bad_answer_does_not_count(self):
        llm.failed("groq/up"), llm.failed("groq/up")
        self.ask()
        self.assertNotIn("groq/up", llm._failures)
        for _ in range(3):
            with self.assertRaises(RuntimeError):
                self.ask(bad_json=True)
        self.assertFalse(llm.tripped("groq/up"))

    def test_when_every_model_is_open_all_are_tried(self):
        for m in ("groq/down", "groq/up"):
            for _ in range(3):
                llm.failed(m)
        self.assertEqual(llm.ready(["groq/down", "groq/up"]), ["groq/down", "groq/up"])
        self.assertEqual(llm.ready(["groq/down", "groq/x"]), ["groq/x"])
