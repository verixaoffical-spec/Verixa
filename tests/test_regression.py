"""T-120 Regression Comparison: each test of a run is tagged against the same test of the previous run of that PR
(else of the repository), or of a run the person picks; another account's runs are never compared."""
from backend.agent_db import TestResultRow, TestRun
from backend.db import SessionLocal

from .test_tickets import TicketRunCase


class RegressionTests(TicketRunCase):
    def add_run(self, run_id, pr, results, project_id=None):
        with SessionLocal() as db:
            run = TestRun(run_id=run_id, project_id=project_id or self.project_id, repo="ada/shop", pr_number=pr,
                          kind="playwright", environment="staging", base_url="http://localhost:8031", status="completed",
                          evidence_dir="x")
            db.add(run)
            db.flush()
            for test_id, status, cls in results:
                db.add(TestResultRow(run_id=run.id, test_id=test_id, title=test_id, file="cart.spec.ts", line=1,
                                     status=status, classification=cls))
            db.commit()

    def test_every_test_is_tagged_against_the_previous_run_of_the_pr(self):
        self.add_run("r1", 4, [("a", "passed", None), ("b", "failed", "real_bug"), ("c", "failed", "real_bug"),
                               ("d", "passed", None), ("gone", "passed", None)])
        self.add_run("r2", 4, [("a", "failed", "real_bug"), ("b", "failed", "real_bug"), ("c", "passed", None),
                               ("d", "failed", "deployment_pending"), ("new", "passed", None)])
        body = self.client.get("/api/runs/r2/compare").json()
        tags = {r["test_id"]: r["tag"] for r in body["rows"]}
        self.assertEqual(tags, {"a": "new failure", "b": "still failing", "c": "fixed", "d": "pending",
                                "gone": "removed test", "new": "new test"})
        self.assertEqual(body["rows"][0]["tag"], "new failure")  # regressions first
        self.assertEqual((body["before"]["run_id"], body["summary"]["new failure"]), ("r1", 1))

    def test_a_first_run_of_a_pr_is_compared_with_the_repositorys_last_run(self):
        self.add_run("main1", 2, [("a", "passed", None)])
        self.add_run("pr1", 9, [("a", "failed", "real_bug")])
        body = self.client.get("/api/runs/pr1/compare").json()
        self.assertEqual((body["before"]["run_id"], body["rows"][0]["tag"]), ("main1", "new failure"))

    def test_no_earlier_run_and_other_accounts_runs(self):
        self.add_run("only", 4, [("a", "passed", None)])
        self.assertEqual(self.client.get("/api/runs/only/compare").json()["rows"], [])
        self.assertEqual(self.client.get("/api/runs/nope/compare").status_code, 404)
        self.assertEqual(self.client.get("/api/runs/only/compare", params={"against": "nope"}).status_code, 404)
