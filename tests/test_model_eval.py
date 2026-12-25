"""T-090: scripts/model_eval.py scores a model's answers right, checked with a fake model (no key, no network)."""
import asyncio
import unittest
from unittest import mock

import litellm

from scripts import model_eval


async def always_real_bug(task, system, user, **kw):
    return {"classification": "real_bug", "reason": "the evidence shows it"}, "fake/model"


async def cites_error_line(task, system, user, **kw):
    return {"summary": "The check failed", "hypothesis": "A value is wrong.", "confidence": "medium",
            "claims": [{"text": "The assertion failed", "cites": ["error:1"]}]}, "fake/model"


class ModelEvalScoring(unittest.TestCase):
    def test_classify_counts_only_labelled_cases(self):
        with mock.patch("backend.failure_classifier.ask", always_real_bug):
            r = asyncio.run(model_eval.run("classify", "fake/model"))
        # 8 cases are labelled real_bug, 3 timeout; the 3 labelled "model" are valid but not scored
        self.assertEqual((r["cases"], r["scored"], r["right"], r["valid"]), (14, 11, 8, 14))

    def test_report_needs_every_required_citation(self):
        with mock.patch("agents.llm.ask", cites_error_line):
            r = asyncio.run(model_eval.run("report", "fake/model"))
        # all 12 answers pass the checks, but only the 6 cases whose required citations are just error:1 are right
        self.assertEqual((r["cases"], r["right"], r["valid"]), (12, 6, 12))

    def test_a_failing_model_scores_nothing(self):
        async def down(*a, **kw):
            raise RuntimeError("All models failed")
        with mock.patch("backend.failure_classifier.ask", down):
            r = asyncio.run(model_eval.run("classify", "fake/model"))
        self.assertEqual((r["right"], r["valid"]), (0, 0))


class Pacing(unittest.TestCase):
    """A busy provider is asked again, and a used-up day stops the run: neither may count as a wrong answer."""
    def ask(self, *answers):
        left = list(answers)

        async def call(**kw):
            a = left.pop(0)
            if isinstance(a, str):
                raise litellm.RateLimitError(a, "groq", "m")
            return a
        with mock.patch.object(model_eval, "GAP", 0):
            return asyncio.run(model_eval.paced(call, [])())

    def test_a_minute_limit_is_asked_again(self):
        self.assertEqual(self.ask("requests per minute", "requests per minute", 7), 7)

    def test_a_daily_limit_stops_at_once(self):
        with self.assertRaises(model_eval.DailyLimit):
            self.ask("requests per day (RPD): Limit 100", 7)


if __name__ == "__main__":
    unittest.main()
