"""T-067 the risk comment under a pull request: off by default, one comment per pull request edited on each new analysis,
secrets hidden, and a GitHub that refuses or cannot be reached costs nothing. GitHub's answers are faked at _call."""
import json
import unittest
from unittest import mock

import httpx
from fastapi import HTTPException
from fastapi.testclient import TestClient

from backend import pr_comment
from backend.accounts import hash_password
from backend.agent_db import AgentBase, RiskAssessment, init_agent_db
from backend.db import Base, Project, SessionLocal, User, engine, init_db
from backend.main import app
from backend.security import seal
from backend.settings import settings

PASSWORD = "Comment-Tester-2026"
SECRET = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"  # the shape of a GitHub token, made up


class FakeGitHub:
    def __init__(self):
        self.comments: list[dict] = [{"id": 1, "body": "Looks good to me", "user": {"login": "someone"}}]
        self.calls: list[tuple[str, str]] = []
        self.down = False

    def __call__(self, method, url, headers=None, params=None, json=None):
        self.calls.append((method, url))
        if self.down:
            raise HTTPException(502, "Could not reach api.github.com")
        assert headers["Authorization"] == "Bearer gh-token"
        if method == "GET":
            assert "sort" not in params  # GitHub ignores it here
            return httpx.Response(200, json=self.comments[(params["page"] - 1) * 100:params["page"] * 100])
        if method == "POST":
            self.comments.append({"id": 100 + len(self.comments), "body": json["body"], "user": {"login": "dev"}})
            return httpx.Response(201, json=self.comments[-1])
        comment_id = int(url.rsplit("/", 1)[1])
        next(c for c in self.comments if c["id"] == comment_id)["body"] = json["body"]
        return httpx.Response(200, json={})


class PrCommentTests(unittest.TestCase):
    def setUp(self):
        AgentBase.metadata.drop_all(engine)  # first: its tables point at projects
        Base.metadata.drop_all(engine)
        init_db()
        init_agent_db()
        with SessionLocal() as db:
            user = User(email="dev@verixa.test", name="Dev", github_login="dev", password_hash=hash_password(PASSWORD), github_token=seal("gh-token"))
            db.add(user)
            db.flush()
            project = Project(user_id=user.id, repo="acme/shop", jira_key="VX", jira_name="Verixa")
            db.add(project)
            db.commit()
            self.project_id = project.id
        self.github = FakeGitHub()
        mock.patch.object(pr_comment, "_call", side_effect=self.github).start()
        mock.patch.object(pr_comment, "github_access_token", return_value="gh-token").start()
        self.addCleanup(mock.patch.stopall)

    def analysis(self, sha="abc1234def", label="High", reasoning="The payment total changed.") -> int:
        with SessionLocal() as db:
            row = RiskAssessment(project_id=self.project_id, repo="acme/shop", pr_number=7, head_sha=sha, state="scored",
                                 risk_label=label, score=8, reasoning=reasoning, test_areas=json.dumps(["checkout total", "coupons"]))
            db.add(row)
            db.commit()
            return row.id

    def switch(self, on: bool):
        with SessionLocal() as db:
            db.get(Project, self.project_id).pr_comments = on
            db.commit()

    def mine(self) -> list[dict]:
        return [c for c in self.github.comments if pr_comment.MARK in c["body"]]

    def test_off_by_default_nothing_is_written(self):
        self.assertIsNone(pr_comment.post_risk(self.analysis()))
        self.assertEqual(self.github.calls, [])

    def test_one_comment_per_pull_request_edited_on_the_next_analysis(self):
        self.switch(True)
        self.assertEqual(pr_comment.post_risk(self.analysis()), "created")
        self.assertIn("Verixa risk: **High**", self.mine()[0]["body"])
        self.assertIn("- checkout total", self.mine()[0]["body"])
        self.assertEqual(pr_comment.post_risk(self.analysis(sha="fff9999aaa", label="Low", reasoning="Only a README line.")), "edited")
        self.assertEqual(len(self.mine()), 1)
        self.assertIn("Verixa risk: **Low**", self.mine()[0]["body"])
        self.assertEqual(self.github.comments[0]["body"], "Looks good to me")  # someone else's comment is untouched

    def test_its_comment_is_found_on_a_long_thread_and_a_copied_marker_is_left_alone(self):
        self.switch(True)
        copied = {"id": 2, "body": pr_comment.MARK + " not Verixa", "user": {"login": "mallory"}}
        self.github.comments = [copied, *({"id": n, "body": "hello", "user": {"login": "someone"}} for n in range(1000, 1150))]
        self.assertEqual(pr_comment.post_risk(self.analysis()), "created")
        self.assertEqual(pr_comment.post_risk(self.analysis(sha="fff9999aaa")), "edited")
        self.assertEqual(copied["body"], pr_comment.MARK + " not Verixa")
        self.assertEqual(len(self.mine()), 2)  # the copied one and Verixa's own

    def test_secrets_are_hidden(self):
        self.switch(True)
        pr_comment.post_risk(self.analysis(reasoning=f"The diff adds {SECRET} to the config."))
        self.assertNotIn(SECRET, self.mine()[0]["body"])

    def test_a_failed_or_waiting_analysis_is_not_commented(self):
        self.switch(True)
        row_id = self.analysis()
        with SessionLocal() as db:
            db.get(RiskAssessment, row_id).state = "failed"
            db.commit()
        self.assertIsNone(pr_comment.post_risk(row_id))
        self.assertEqual(self.github.calls, [])

    def test_github_out_of_reach_costs_nothing(self):
        self.switch(True)
        self.github.down = True
        self.assertIsNone(pr_comment.post_risk(self.analysis()))  # no exception

    def test_the_switch_and_the_session(self):
        client = TestClient(app, base_url=settings.public_url, headers={"Origin": settings.public_url})
        self.assertEqual(client.post("/api/github/pr-comments", json={"on": True}).status_code, 401)
        self.assertEqual(client.post("/auth/login", json={"email": "dev@verixa.test", "password": PASSWORD}).status_code, 200)
        self.assertFalse(client.get("/api/session").json()["project"]["pr_comments"])
        self.assertEqual(client.post("/api/github/pr-comments", json={"on": True}).json(), {"pr_comments": True})
        self.assertTrue(client.get("/api/session").json()["project"]["pr_comments"])
        other = TestClient(app, base_url=settings.public_url, headers={"Origin": "https://evil.example"}, cookies=client.cookies)
        self.assertEqual(other.post("/api/github/pr-comments", json={"on": False}).status_code, 403)


if __name__ == "__main__":
    unittest.main()
