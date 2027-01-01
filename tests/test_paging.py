"""Hardening item 9: a list answers its newest rows and how many there are, and the search covers every saved row."""
from datetime import timedelta

from backend.agent_db import AgentBase, Approval, PullRequest, RiskAssessment, TestRun, Ticket
from backend.db import Project, SessionLocal, engine, now

from .test_crud import CrudTestCase

PULLS = "/api/analysis/repo-pulls"


class PagingTests(CrudTestCase):
    def setUp(self):
        super().setUp()
        uid = self.connected_user(repo="ada/shop")
        with SessionLocal() as db:
            pid = db.query(Project).filter_by(user_id=uid).one().id
            own = {"project_id": pid, "repo": "ada/shop"}
            for n in range(1, 131):  # 130 is the newest
                db.add(PullRequest(number=n, title="Refund 50% of an order" if n == 3 else f"Change {n}", author="Carol" if n == 5 else "ada",
                                   state="open", head_ref="old" if n < 3 else "new", base_ref="main",
                                   gh_updated_at=now() - timedelta(hours=200 - n), listed_at=now(), **own))
            for label in ("Low", "High"):
                db.add(RiskAssessment(pr_number=3, head_sha=label * 5, state="scored", risk_label=label, score=1, **own))
                db.flush()
            run = TestRun(run_id="p", kind="newman", environment="staging", base_url="http://s", status="completed", evidence_dir="x", **own)
            db.add(run)
            db.flush()
            for n in range(3):
                db.add(Approval(pr_number=1, gate="run", state="results_ready", **own))
                db.add(Ticket(pr_number=1, run_id=run.id, test_id=f"t{n}", title=f"T{n}", severity="low", basis="evidence_only", draft="{}", **own))
            db.commit()

    def tearDown(self):
        with engine.begin() as c:
            for table in reversed(AgentBase.metadata.sorted_tables):
                c.execute(table.delete())
        super().tearDown()

    def pulls(self, **params) -> tuple[list[int], int]:
        body = self.client.get(PULLS, params=params).json()
        return [p["number"] for p in body["items"]], body["total"]

    def test_the_newest_pull_requests_come_first_and_more_can_be_asked_for(self):
        self.assertEqual(self.pulls(), (list(range(130, 30, -1)), 130))
        self.assertEqual(self.pulls(limit=200), (list(range(130, 0, -1)), 130))
        self.assertEqual(self.pulls(branch="old"), ([2, 1], 2))
        for wrong in (0, 1001):
            self.assertEqual(self.client.get(PULLS, params={"limit": wrong}).status_code, 422)

    def test_the_search_finds_rows_the_screen_has_not_loaded(self):
        self.assertEqual(self.pulls(q="refund"), ([3], 1))
        self.assertEqual(self.pulls(q="carol"), ([5], 1))
        self.assertEqual(self.pulls(q="#13"), ([130, 113, 13], 3))
        self.assertEqual(self.pulls(q="50%"), ([3], 1))  # a percent sign is a character here, not "anything"
        self.assertEqual(self.pulls(q="refund", branch="old"), ([], 0))

    def test_an_old_pull_request_still_says_its_risk(self):
        item, = self.client.get(PULLS, params={"q": "refund"}).json()["items"]
        self.assertEqual(item["risk_label"], "High")  # the newest analysis
        self.assertIsNotNone(item["analysis_id"])

    def test_tickets_and_runs_say_how_many_there_are(self):
        for path in ("/api/tickets", "/api/runs"):
            body = self.client.get(path, params={"limit": 2}).json()
            self.assertEqual((len(body["items"]), body["total"]), (2, 3), path)


del CrudTestCase