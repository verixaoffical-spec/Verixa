"""T-079: the run lists load many runs in a fixed number of queries, with the same answer as one run at a time."""
import unittest
from contextlib import contextmanager

from sqlalchemy import event, select

from backend import run_store, test_service
from backend.agent_db import AgentBase, Approval, EvidenceRow, TestResultRow, TestRun, init_agent_db
from backend.db import Base, Project, SessionLocal, User, engine, init_db


@contextmanager
def counted():
    seen = []
    listener = lambda *a: seen.append(1)  # noqa: E731
    event.listen(engine, "before_cursor_execute", listener)
    try:
        yield seen
    finally:
        event.remove(engine, "before_cursor_execute", listener)


class BatchedRuns(unittest.TestCase):
    def setUp(self):
        AgentBase.metadata.drop_all(engine)
        Base.metadata.drop_all(engine)
        init_db()
        init_agent_db()
        with SessionLocal() as db:
            user = User(email="ada@example.com")
            db.add(user)
            db.flush()
            project = Project(user_id=user.id, repo="ada/shop", jira_key="QA", jira_name="QA")
            db.add(project)
            db.flush()
            self.approvals = []
            for k in range(3):
                ap = Approval(project_id=project.id, repo="ada/shop", pr_number=k + 1, gate="run", state="results_ready")
                db.add(ap)
                db.flush()
                self.approvals.append(ap.id)
                for r in range(k):  # 0, 1 and 2 runs: a press without runs still gets its summary
                    run = TestRun(run_id=f"r{k}-{r}", project_id=project.id, kind="playwright", environment="staging",
                                  base_url="http://s", status="completed", evidence_dir="x", approval_id=ap.id)
                    db.add(run)
                    db.flush()
                    for j in range(3):
                        t = TestResultRow(run_id=run.id, test_id=f"t{j}", title="t", file="a.spec.ts", line=j,
                                          status="failed" if j == 0 else "passed",
                                          classification="real_bug" if j == 0 else None)
                        db.add(t)
                        db.flush()
                        db.add_all(EvidenceRow(result_id=t.id, kind=kind, path=f"t{j}.{kind}") for kind in ("png", "zip"))
            db.commit()

    def tearDown(self):
        AgentBase.metadata.drop_all(engine)
        Base.metadata.drop_all(engine)

    def test_load_runs_matches_load_run_in_two_queries(self):
        with SessionLocal() as db:
            runs = list(db.scalars(select(TestRun).order_by(TestRun.id)))
            one_by_one = [run_store.load_run(r.run_id, session=db) for r in runs]
            with counted() as seen:
                batched = run_store.load_runs(runs, db)
        self.assertEqual(batched, one_by_one)
        self.assertEqual(len(seen), 2)
        self.assertEqual([e["path"] for e in batched[0]["results"][0]["evidence"]], ["t0.png", "t0.zip"])
        self.assertEqual(run_store.load_runs([], SessionLocal()), [])
        # fixed expectations too, since load_run itself now goes through load_runs
        self.assertEqual([b["run_id"] for b in batched], ["r1-0", "r2-0", "r2-1"])
        for b in batched:
            self.assertEqual([(r["test_id"], r["status"]) for r in b["results"]], [("t0", "failed"), ("t1", "passed"), ("t2", "passed")])
            self.assertEqual([len(r["evidence"]) for r in b["results"]], [2, 2, 2])

    def test_summaries_match_summary_with_a_fixed_number_of_queries(self):
        with SessionLocal() as db:
            presses = [db.get(Approval, i) for i in self.approvals]
            one_by_one = [test_service.summary(db, a) for a in presses]
            with counted() as seen:
                batched = test_service.summaries(db, presses)
        self.assertEqual(batched, one_by_one)
        self.assertEqual(len(seen), 3)  # runs, results, evidence, whatever the number of presses and runs
        self.assertEqual([len(s["runs"]) for s in batched], [0, 1, 2])
        self.assertEqual(batched[2]["counts"]["real_bug"], 2)
        # fixed expectations too, since summary itself now goes through summaries
        self.assertEqual([[r["run_id"] for r in s["runs"]] for s in batched], [[], ["r1-0"], ["r2-0", "r2-1"]])
        self.assertEqual([(s["counts"]["passed"], s["counts"]["failed"]) for s in batched], [(0, 0), (2, 1), (4, 2)])
        self.assertEqual(test_service.summaries(SessionLocal(), []), [])


if __name__ == "__main__":
    unittest.main()
