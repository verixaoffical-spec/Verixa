"""Hardening item 8: a list costs the same number of database queries with 12 rows as with 2."""
from datetime import timedelta

from backend import answers, pull_requests
from backend.agent_db import AgentBase, AgentStep, Approval, PullRequest, RiskAssessment, TestDraft, TestResultRow, TestRun, Ticket
from backend.db import AuditEntry, Invitation, JiraBoard, JiraTask, Membership, Project, SessionLocal, SpecFile, User, engine, now

from .test_crud import CrudTestCase
from .test_speed_api import counted

LISTS = ("/api/session", "/api/analysis/pull-requests", "/api/analysis/overview?days=30", "/api/analysis/repo-pulls", "/api/runs",
         "/api/runs?pr_number=1", "/api/drafts?pr_number=1", "/api/tickets", "/api/tickets?pr_number=1", "/api/team", "/api/team/audit",
         "/api/jira", "/api/workflow?pr_number=1")


def on_github(numbers) -> list[dict]:
    return [{"number": n, "title": f"Change {n}", "state": "open", "user": {"login": "ada"}, "head": {"sha": "a" * 40, "ref": f"b{n}"},
             "base": {"ref": "main"}} for n in numbers]


class FlatQueries(CrudTestCase):
    def setUp(self):
        super().setUp()
        self.uid = self.connected_user(repo="ada/shop")
        with SessionLocal() as db:
            self.project = db.query(Project).filter_by(user_id=self.uid).one().id
            db.add(JiraBoard(project_id=self.project, methodology="kanban", statuses="[]", initial_status="1", done_status="2",
                             auto_file=False, auto_done=False, tried_at=now() + timedelta(hours=1)))  # so Jira is not read
            db.commit()
        self.rows = 0

    def tearDown(self):
        with engine.begin() as c:
            for table in reversed(AgentBase.metadata.sorted_tables):
                c.execute(table.delete())
        super().tearDown()

    def grow(self, upto: int):
        """Every table a list reads gets rows, up to this many."""
        pid, repo = self.project, "ada/shop"
        with SessionLocal() as db:
            for n in range(self.rows + 1, upto + 1):
                other = User(email=f"p{n}@example.com", name=f"P{n}")
                boss = User(email=f"boss{n}@example.com", name=f"Boss {n}")
                press = Approval(project_id=pid, repo=repo, pr_number=1, gate="run", state="results_ready", approved_by=self.uid)
                db.add_all([other, boss, press])
                db.flush()
                run = TestRun(run_id=f"flat-{n}", project_id=pid, repo=repo, pr_number=1, kind="newman", environment="staging",
                              base_url="http://s", status="completed", evidence_dir="x", approval_id=press.id)
                db.add(run)
                db.flush()
                db.add_all([
                    Membership(user_id=other.id, workspace_id=self.uid, role="member"),
                    Invitation(workspace_id=self.uid, email=f"new{n}@example.com", role="viewer", expires_at=now() + timedelta(days=1)),
                    Invitation(workspace_id=boss.id, email="ada@example.com", role="viewer", expires_at=now() + timedelta(days=1)),
                    AuditEntry(workspace_id=self.uid, user_id=other.id, action="login"),
                    RiskAssessment(project_id=pid, repo=repo, pr_number=n, head_sha=f"{n:040x}", state="scored", risk_label="Low", score=1),
                    PullRequest(project_id=pid, repo=repo, number=n, title="t", state="open", head_ref=f"b{n}", base_ref="main"),
                    TestResultRow(run_id=run.id, test_id="t", title="t", file="a", line=1, status="failed", classification="real_bug"),
                    TestDraft(project_id=pid, repo=repo, pr_number=1, area="a", kind="ui", priority="low", name="a.spec.ts", content="x",
                              source="template", compiled=True),
                    Ticket(project_id=pid, repo=repo, pr_number=1, run_id=run.id, test_id=f"t{n}", title="t", severity="low",
                           basis="evidence_only", draft="{}", state="filed", jira_key=f"QA-{n}"),
                    JiraTask(project_id=pid, key=f"QA-{n}", summary="s", kind="Bug", status_id="1", status="To Do", category="new"),
                    SpecFile(project_id=pid, name=f"{n}.spec.ts", content="x", size=1, test_count=1),
                    AgentStep(repo=repo, pr_number=1, run_id="r", at=now(), event="e", stage="analysis", level="info", text="t", done=False),
                ])
            db.commit()
        self.rows = upto

    def costs(self) -> dict[str, int]:
        out = {}
        for path in LISTS:
            answers.forget()  # what is measured is working the answer out, not the kept copy
            with counted() as seen:
                res = self.client.get(path)
            self.assertEqual(res.status_code, 200, f"{path}: {res.text[:300]}")
            out[path] = len(seen)
        return out

    def test_no_list_asks_once_per_row(self):
        self.grow(2)
        few = self.costs()
        self.grow(12)
        self.assertEqual(self.costs(), few)

    def test_saving_githubs_list_does_not_ask_once_per_pull_request(self):
        self.grow(12)

        def cost(numbers) -> int:
            with SessionLocal() as db, counted() as seen:
                project = db.get(Project, self.project)
                self.assertEqual(pull_requests.save(db, project, on_github(numbers), listed=True), len(numbers))
                db.commit()
            return len(seen)
        cost(range(1, 13))  # the first time writes the missing authors
        self.assertEqual(cost(range(1, 13)), cost(range(1, 3)))
        with SessionLocal() as db:
            self.assertEqual({a.author for a in db.query(RiskAssessment)}, {"ada"})


del CrudTestCase