"""T-055: a short GitHub problem does not fail an analysis, and a server restart does not leave one running for ever."""
import time
import unittest
from unittest import mock

import httpx
from fastapi.testclient import TestClient

from agents import github_client as gh
from backend.agent_db import RiskAssessment
from backend.db import SessionLocal
from backend.main import app

from .test_analysis_integration import AnalysisTestCase, payload
from .test_crud import row

OK = httpx.Response(200, json={"total_count": 3})


class GithubReads(unittest.TestCase):
    def read(self, *answers):
        """Asks a GitHub that gives these answers in turn. Returns (result or error, requests made, waits)."""
        left, asked, waits = list(answers), [], []

        def handler(request):
            asked.append(request)
            answer = left.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer
        real = httpx.Client
        with mock.patch.object(gh.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(handler), **kw)), \
             mock.patch.object(gh.time, "sleep", waits.append):
            try:
                result = gh.count_defects("ada/shop", "cart")
            except httpx.HTTPError as exc:
                result = exc
        return result, len(asked), waits

    def test_a_dropped_connection_and_a_502_are_tried_again(self):
        self.assertEqual(self.read(httpx.ConnectError("reset"), httpx.Response(502), OK), (3, 3, [1, 2]))

    def test_a_short_rate_limit_waits_as_long_as_github_asks(self):
        self.assertEqual(self.read(httpx.Response(403, headers={"retry-after": "7"}), OK), (3, 2, [7]))
        soon = {"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(int(time.time()) + 5)}
        result, asked, waits = self.read(httpx.Response(403, headers=soon), OK)
        self.assertEqual((result, asked), (3, 2))
        self.assertTrue(0 < waits[0] <= 6, waits)

    def test_a_long_rate_limit_is_an_error_at_once(self):
        hour = {"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(int(time.time()) + 3000)}
        result, asked, waits = self.read(httpx.Response(403, headers=hour))
        self.assertIsInstance(result, httpx.HTTPStatusError)
        self.assertEqual((asked, waits), (1, []))

    def test_an_answer_that_will_not_change_is_not_asked_again(self):
        for status in (401, 403, 404, 422):
            result, asked, waits = self.read(httpx.Response(status))
            self.assertIsInstance(result, httpx.HTTPStatusError, status)
            self.assertEqual((asked, waits), (1, []), status)

    def test_it_stops_after_three_tries(self):
        result, asked, _ = self.read(*[httpx.Response(503)] * 3)
        self.assertIsInstance(result, httpx.HTTPStatusError)
        self.assertEqual(asked, 3)
        result, asked, _ = self.read(*[httpx.ConnectError("down")] * 3)
        self.assertIsInstance(result, httpx.ConnectError)
        self.assertEqual(asked, 3)

    def test_the_whole_read_has_a_time_limit(self):
        with mock.patch.object(gh, "READ_LIMIT", -1):
            result, asked, _ = self.read()
        self.assertIsInstance(result, httpx.ReadTimeout)
        self.assertEqual(asked, 0)


class Restart(AnalysisTestCase):
    def test_an_analysis_cut_off_by_a_restart_can_be_run_again(self):
        self.connected_user()
        with self.fake_manager():
            self.deliver(payload())
        rid = row(RiskAssessment).id
        for state in ("queued", "running"):
            with SessionLocal() as db:
                db.get(RiskAssessment, rid).state = state
                db.commit()
            with TestClient(app):  # the server starts
                pass
            saved = row(RiskAssessment, id=rid)
            self.assertEqual(saved.state, "failed")
            self.assertIn("Press Re-Analyze", saved.errors)
        with self.fake_manager():  # GitHub's Redeliver button works too
            self.deliver(payload())
        self.assertEqual(row(RiskAssessment, id=rid).state, "scored")

    def test_a_finished_analysis_is_left_alone(self):
        self.connected_user()
        with self.fake_manager():
            self.deliver(payload())
        with TestClient(app):
            pass
        self.assertEqual(row(RiskAssessment).state, "scored")
