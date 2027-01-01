"""T-130 Cross-PR risk trends: the Overview says whether the risk label predicted what the tests found: per label, how
many pull requests were tested, had real bugs and got tickets filed; and which modules the real bugs were in. A new run
or ticket decision changes the kept answer."""
from backend.agent_db import TestResultRow, TestRun, Ticket
from backend.db import SessionLocal

from .test_overview_analytics import OverviewAnalytics


class RiskOutcomes(OverviewAnalytics):
    def add_run(self, pr, results, filed=0):
        with SessionLocal() as db:
            run = TestRun(run_id=f"r{pr}-{len(results)}", project_id=self.project, repo="ada/shop", pr_number=pr,
                          kind="playwright", environment="staging", base_url="http://x", status="completed", evidence_dir="x")
            db.add(run)
            db.flush()
            for i, (status, cls) in enumerate(results):
                db.add(TestResultRow(run_id=run.id, test_id=f"t{i}", title="t", file="f", line=1, status=status, classification=cls))
            for i in range(filed):
                db.add(Ticket(project_id=self.project, repo="ada/shop", pr_number=pr, run_id=run.id, test_id=f"t{i}",
                              title="bug", severity="high", basis="evidence_only", draft="{}", state="filed"))
            db.commit()

    def test_risk_labels_against_what_the_tests_found(self):
        self.add(1, "High", 9, module="src/pay")
        self.add(2, "High", 8, module="src/pay")
        self.add(3, "Low", 2, module="docs")
        self.add_run(1, [("failed", "real_bug"), ("failed", "real_bug"), ("passed", None)], filed=1)
        self.add_run(2, [("passed", None)])
        data = self.get()
        self.assertEqual(data["outcomes"]["High"], {"prs": 2, "tested": 2, "with_bugs": 1, "real_bugs": 2, "tickets": 1})
        self.assertEqual(data["outcomes"]["Low"], {"prs": 1, "tested": 0, "with_bugs": 0, "real_bugs": 0, "tickets": 0})
        self.assertEqual(data["bug_modules"], [{"name": "src/pay", "real_bugs": 2}])

    def test_a_new_run_changes_the_kept_answer(self):
        self.add(1, "High", 9)
        self.assertEqual(self.get()["outcomes"]["High"]["tested"], 0)
        self.add_run(1, [("failed", "timeout")])
        self.assertEqual(self.get()["outcomes"]["High"]["tested"], 1)
