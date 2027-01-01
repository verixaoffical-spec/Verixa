"""Hardening item 11: an analysis or drafting that takes long answers "running" soon, goes on, and gives its result later."""
import asyncio
from unittest import mock

import httpx

from backend import analysis_api, drafts_api, long_jobs
from backend.agent_db import RiskAssessment
from backend.coverage_gaps import GapReport
from backend.db import Project, SessionLocal
from backend.main import app

from . import test_analysis_integration as base

ANALYSE, DRAFTS = "/api/analysis/analyse", "/api/drafts"


class LongWork(base.AnalysisTestCase):
    def setUp(self):
        super().setUp()
        uid = self.connected_user(repo="ada/shop")
        with SessionLocal() as db:
            self.project = db.query(Project).filter_by(user_id=uid).one().id
            row = RiskAssessment(project_id=self.project, repo="ada/shop", pr_number=4, head_sha="a" * 40, state="scored",
                                 risk_label="Low", score=1)
            db.add(row)
            db.commit()
            self.row = row.id
        long_jobs._jobs.clear()
        self.addCleanup(long_jobs._jobs.clear)

    def visit(self, steps, wait: float = 0.2):
        """Runs `steps(page)` with every request in one event loop, as on the real server."""
        async def go():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url=str(self.client.base_url),
                                         cookies=dict(self.client.cookies), timeout=30) as page:
                await steps(page)
        with mock.patch.object(long_jobs, "WAIT", wait):
            asyncio.run(go())

    def slow(self, outcome):
        self.gate = asyncio.Event()

        async def work(*_args, **_kwargs):
            await self.gate.wait()
            if isinstance(outcome, Exception):
                raise outcome
            return outcome
        return work

    def test_a_slow_analysis_is_answered_later(self):
        async def steps(page):
            first = await page.post(ANALYSE, json={"pr_number": 4})
            self.assertEqual((first.status_code, first.json()), (202, {"running": True}))
            self.assertEqual((await page.post(ANALYSE, json={"pr_number": 4})).status_code, 409)  # not started twice
            self.assertEqual((await page.get(ANALYSE, params={"pr_number": 4})).status_code, 202)
            self.gate.set()
            for _ in range(2):  # a second tab, or a page that lost the first answer, can read it too
                res = await page.get(ANALYSE, params={"pr_number": 4})
                self.assertEqual((res.status_code, res.json()["id"], res.json()["risk_label"]), (200, self.row, "Low"))
            self.assertNotIn((self.project, 4), analysis_api._analysing)
        with mock.patch.object(analysis_api, "analyse_now", self.slow(self.row)):
            self.visit(steps)

    def test_a_page_that_leaves_does_not_stop_the_work(self):
        async def steps(page):
            with self.assertRaises(asyncio.TimeoutError):
                await asyncio.wait_for(page.post(ANALYSE, json={"pr_number": 4}), 1)
            self.gate.set()
            self.assertEqual((await page.get(ANALYSE, params={"pr_number": 4})).json()["id"], self.row)
        with mock.patch.object(analysis_api, "analyse_now", self.slow(self.row)):
            self.visit(steps, wait=20)

    def test_a_slow_failure_is_told_later(self):
        async def steps(page):
            self.assertEqual((await page.post(ANALYSE, json={"pr_number": 4})).status_code, 202)
            self.gate.set()
            res = await page.get(ANALYSE, params={"pr_number": 4})
            self.assertEqual((res.status_code, res.json()["detail"]), (502, "GitHub said no"))
            self.assertNotIn((self.project, 4), analysis_api._analysing)
        with mock.patch.object(analysis_api, "analyse_now", self.slow(ValueError("GitHub said no"))):
            self.visit(steps)

    def test_slow_drafting_is_answered_later(self):
        async def steps(page):
            self.assertEqual((await page.post(DRAFTS, json={"pr_number": 4})).status_code, 202)
            self.assertEqual((await page.post(DRAFTS, json={"pr_number": 4})).status_code, 409)
            self.gate.set()
            res = await page.get(f"{DRAFTS}/answer", params={"pr_number": 4})
            self.assertEqual((res.status_code, res.json()["items"]), (200, []))
            self.assertNotIn((self.project, 4), drafts_api.DRAFTING)
        report = mock.Mock(spec=GapReport)
        report.model_dump.return_value = {"gaps": []}
        with mock.patch.object(drafts_api.draft_service, "draft_pr", self.slow((report, []))):
            self.visit(steps)

    def test_nothing_running_is_404_and_signed_out_is_401(self):
        self.assertEqual(self.client.get(ANALYSE, params={"pr_number": 4}).status_code, 404)
        self.assertEqual(self.client.get(f"{DRAFTS}/answer", params={"pr_number": 4}).status_code, 404)
        self.assertEqual(self.new_client().get(ANALYSE, params={"pr_number": 4}).status_code, 401)
